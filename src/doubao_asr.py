"""Fail-closed Volcengine Doubao Seed ASR 2.0 shadow client.

This module is intentionally independent from Jarvis action routing. It accepts
bounded PCM audio and returns text evidence; it has no computer-operation API.
"""

from __future__ import annotations

import gzip
import io
import json
import struct
import threading
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Mapping, Optional

import websocket


DEFAULT_ENDPOINT = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel_async"
DEFAULT_RESOURCE_ID = "volc.seedasr.sauc.duration"
DEFAULT_SAMPLE_RATE = 16_000
DEFAULT_MAX_AUDIO_SECONDS = 20.0
MAX_SERVER_FRAME_BYTES = 2 * 1024 * 1024
MAX_DECOMPRESSED_BYTES = 2 * 1024 * 1024

_MSG_FULL_CLIENT_REQUEST = 0x1
_MSG_AUDIO_ONLY_REQUEST = 0x2
_MSG_FULL_SERVER_RESPONSE = 0x9
_MSG_ERROR = 0xF
_FLAG_NO_SEQUENCE = 0x0
_FLAG_FINAL_NO_SEQUENCE = 0x2
_SER_NONE = 0x0
_SER_JSON = 0x1
_COMP_GZIP = 0x1
_SUCCESS_CODES = {0, 1000, 20_000_000}


class DoubaoASRError(RuntimeError):
    """A sanitized ASR failure that never includes credential material."""


@dataclass(frozen=True)
class DoubaoASRConfig:
    endpoint: str = DEFAULT_ENDPOINT
    resource_id: str = DEFAULT_RESOURCE_ID
    sample_rate: int = DEFAULT_SAMPLE_RATE
    chunk_ms: int = 200
    connect_timeout_seconds: float = 8.0
    final_timeout_seconds: float = 12.0
    max_audio_seconds: float = DEFAULT_MAX_AUDIO_SECONDS

    def validate(self) -> None:
        if self.endpoint != DEFAULT_ENDPOINT:
            raise DoubaoASRError("Only the pinned Doubao ASR endpoint is allowed")
        if self.resource_id != DEFAULT_RESOURCE_ID:
            raise DoubaoASRError("Only the enabled ASR 2.0 hourly resource is allowed")
        if self.sample_rate != DEFAULT_SAMPLE_RATE:
            raise DoubaoASRError("Doubao shadow input must be 16 kHz PCM")
        if not 50 <= self.chunk_ms <= 1000:
            raise DoubaoASRError("Audio chunk duration is outside the safe range")
        if not 1.0 <= self.max_audio_seconds <= 60.0:
            raise DoubaoASRError("Maximum audio duration is outside the safe range")


@dataclass(frozen=True)
class DoubaoASRResult:
    text: str
    request_id: str
    latency_seconds: float
    audio_seconds: float
    service_log_id: str = ""


@dataclass(frozen=True)
class _ServerFrame:
    message_type: int
    flags: int
    payload: bytes
    error_code: int = 0

    @property
    def is_final(self) -> bool:
        return self.flags in (_FLAG_FINAL_NO_SEQUENCE, 0x3)


Connector = Callable[..., Any]


def _build_header(message_type: int, flags: int, serialization: int) -> bytes:
    return bytes(
        [
            0x11,
            (message_type << 4) | flags,
            (serialization << 4) | _COMP_GZIP,
            0x00,
        ]
    )


def _build_full_request(payload: Mapping[str, Any]) -> bytes:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    ).encode("utf-8")
    compressed = gzip.compress(encoded)
    return (
        _build_header(_MSG_FULL_CLIENT_REQUEST, _FLAG_NO_SEQUENCE, _SER_JSON)
        + struct.pack(">I", len(compressed))
        + compressed
    )


def _build_audio_request(audio: bytes, *, final: bool) -> bytes:
    compressed = gzip.compress(audio)
    flags = _FLAG_FINAL_NO_SEQUENCE if final else _FLAG_NO_SEQUENCE
    return (
        _build_header(_MSG_AUDIO_ONLY_REQUEST, flags, _SER_NONE)
        + struct.pack(">I", len(compressed))
        + compressed
    )


def _bounded_gzip_decompress(payload: bytes) -> bytes:
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(payload)) as stream:
            decoded = stream.read(MAX_DECOMPRESSED_BYTES + 1)
    except (OSError, EOFError) as exc:
        raise DoubaoASRError("Doubao returned invalid compressed data") from exc
    if len(decoded) > MAX_DECOMPRESSED_BYTES:
        raise DoubaoASRError("Doubao response exceeded the safe size limit")
    return decoded


def _parse_server_frame(data: bytes) -> _ServerFrame:
    if not isinstance(data, bytes) or not 4 <= len(data) <= MAX_SERVER_FRAME_BYTES:
        raise DoubaoASRError("Doubao returned an invalid binary frame")
    header_size = (data[0] & 0x0F) * 4
    if header_size < 4 or len(data) < header_size:
        raise DoubaoASRError("Doubao returned an invalid frame header")
    message_type = (data[1] >> 4) & 0x0F
    flags = data[1] & 0x0F
    compression = data[2] & 0x0F
    offset = header_size

    if message_type == _MSG_ERROR:
        if len(data) < offset + 8:
            raise DoubaoASRError("Doubao returned a malformed error frame")
        error_code = struct.unpack(">I", data[offset : offset + 4])[0]
        offset += 4
        payload_size = struct.unpack(">I", data[offset : offset + 4])[0]
        offset += 4
    else:
        if flags in (0x1, 0x3):
            if len(data) < offset + 4:
                raise DoubaoASRError("Doubao response omitted its sequence")
            offset += 4
        if len(data) < offset + 4:
            raise DoubaoASRError("Doubao response omitted its payload size")
        payload_size = struct.unpack(">I", data[offset : offset + 4])[0]
        offset += 4
        error_code = 0

    if payload_size > MAX_SERVER_FRAME_BYTES or len(data) != offset + payload_size:
        raise DoubaoASRError("Doubao response payload length is invalid")
    payload = data[offset:]
    if compression == _COMP_GZIP and payload:
        payload = _bounded_gzip_decompress(payload)
    elif compression not in (0, _COMP_GZIP):
        raise DoubaoASRError("Doubao used an unsupported compression mode")
    return _ServerFrame(message_type, flags, payload, error_code)


def _decode_response_payload(payload: bytes) -> dict[str, Any]:
    try:
        value = json.loads(payload.decode("utf-8")) if payload else {}
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DoubaoASRError("Doubao returned invalid JSON") from exc
    if not isinstance(value, dict):
        raise DoubaoASRError("Doubao response JSON must be an object")
    return value


def _status_code(payload: Mapping[str, Any]) -> int:
    for key in ("code", "status_code"):
        if key in payload:
            try:
                return int(payload[key])
            except (TypeError, ValueError):
                return -1
    return 0


def _extract_text(payload: Mapping[str, Any]) -> str:
    result = payload.get("result")
    if not isinstance(result, Mapping):
        return ""
    text = result.get("text")
    if isinstance(text, str):
        return text[:10_000]
    utterances = result.get("utterances")
    if isinstance(utterances, list):
        parts = [
            item.get("text", "")
            for item in utterances
            if isinstance(item, Mapping) and isinstance(item.get("text"), str)
        ]
        return "".join(parts)[:10_000]
    return ""


class _RetryWithFreshConnection(Exception):
    """A pre-opened connection failed early and produced no transcript."""


class DoubaoASRClient:
    """One utterance per connection, optionally opened ahead of the audio.

    ``prepare()`` performs only the WebSocket handshake so that it does not
    sit between the end of speech and the transcript. It sends no audio and no
    request payload; audio is uploaded exclusively by ``transcribe_pcm``,
    which the caller invokes only after speaker verification.
    """

    # An idle pre-opened socket older than this is discarded, not trusted.
    WARM_MAX_AGE_SECONDS = 10.0
    # A pre-opened socket that stays silent this long is assumed dead.
    WARM_FIRST_FRAME_TIMEOUT_SECONDS = 5.0
    # A pre-opened socket is only an optimization: if it fails for any reason
    # within this budget, the request is repeated on a fresh connection, which
    # is the original behaviour. Later failures fail closed without retrying
    # so a slow service cannot double the wait.
    WARM_RETRY_BUDGET_SECONDS = 6.0

    def __init__(
        self,
        api_key: str,
        *,
        config: Optional[DoubaoASRConfig] = None,
        connector: Connector = websocket.create_connection,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not api_key or "\n" in api_key or "\r" in api_key:
            raise DoubaoASRError("Doubao API Key is missing or malformed")
        self._api_key = api_key
        self._config = config or DoubaoASRConfig()
        self._config.validate()
        self._connector = connector
        self._clock = clock
        self._warm_lock = threading.Lock()
        self._warm: Optional[tuple[Any, str, float]] = None
        self._warm_generation = 0

    def _connect(self) -> tuple[Any, str]:
        request_id = str(uuid.uuid4())
        headers = [
            f"X-Api-Key: {self._api_key}",
            f"X-Api-Resource-Id: {self._config.resource_id}",
            f"X-Api-Request-Id: {request_id}",
            "X-Api-Sequence: -1",
            f"X-Api-Connect-Id: {uuid.uuid4()}",
        ]
        ws = self._connector(
            self._config.endpoint,
            header=headers,
            timeout=self._config.connect_timeout_seconds,
            enable_multithread=False,
        )
        return ws, request_id

    @staticmethod
    def _close(ws: Any) -> None:
        try:
            ws.close()
        except Exception:
            pass

    def prepare(self) -> bool:
        """Open a connection ahead of time. Never raises, never sends audio."""
        with self._warm_lock:
            warm = self._warm
            if warm is not None and self._clock() - warm[2] <= self.WARM_MAX_AGE_SECONDS:
                return True
            self._warm = None
            self._warm_generation += 1
            generation = self._warm_generation
        if warm is not None:
            self._close(warm[0])
        try:
            ws, request_id = self._connect()
        except Exception:
            return False
        with self._warm_lock:
            # discard()/transcribe_pcm() may have run while connecting.
            if generation == self._warm_generation and self._warm is None:
                self._warm = (ws, request_id, self._clock())
                return True
        self._close(ws)
        return False

    def discard(self) -> None:
        """Drop any pre-opened connection, e.g. on standby, DND or shutdown."""
        with self._warm_lock:
            warm, self._warm = self._warm, None
            self._warm_generation += 1
        if warm is not None:
            self._close(warm[0])

    def _take_warm(self) -> Optional[tuple[Any, str]]:
        with self._warm_lock:
            warm, self._warm = self._warm, None
            self._warm_generation += 1
        if warm is None:
            return None
        if self._clock() - warm[2] > self.WARM_MAX_AGE_SECONDS:
            self._close(warm[0])
            return None
        return warm[0], warm[1]

    def transcribe_pcm(self, pcm_s16le: bytes) -> DoubaoASRResult:
        if not pcm_s16le or len(pcm_s16le) % 2:
            raise DoubaoASRError("Audio must contain complete 16-bit PCM samples")
        audio_seconds = len(pcm_s16le) / (self._config.sample_rate * 2)
        if audio_seconds < 0.1:
            raise DoubaoASRError("Audio shorter than 100 ms is rejected")
        if audio_seconds > self._config.max_audio_seconds:
            raise DoubaoASRError("Audio exceeds the configured shadow-test limit")

        started = self._clock()
        warm = self._take_warm()
        if warm is not None:
            try:
                return self._exchange(
                    warm[0], warm[1], pcm_s16le, audio_seconds, started, warm=True
                )
            except _RetryWithFreshConnection:
                # No transcript was returned, so nothing can have been acted
                # on. Fall back to the original fresh-connection path.
                pass
        try:
            ws, request_id = self._connect()
        except Exception as exc:
            raise DoubaoASRError("Doubao ASR connection or transport failed") from exc
        return self._exchange(ws, request_id, pcm_s16le, audio_seconds, started, warm=False)

    def _exchange(
        self,
        ws: Any,
        request_id: str,
        pcm_s16le: bytes,
        audio_seconds: float,
        started: float,
        *,
        warm: bool,
    ) -> DoubaoASRResult:
        answered = False
        exchange_started = self._clock()

        def may_retry() -> bool:
            return warm and (
                self._clock() - exchange_started <= self.WARM_RETRY_BUDGET_SECONDS
            )

        try:
            ws.send_binary(_build_full_request(self._request_payload()))
            chunk_bytes = self._config.sample_rate * 2 * self._config.chunk_ms // 1000
            for offset in range(0, len(pcm_s16le), chunk_bytes):
                ws.send_binary(
                    _build_audio_request(pcm_s16le[offset : offset + chunk_bytes], final=False)
                )
            ws.send_binary(_build_audio_request(b"", final=True))

            deadline = self._clock() + self._config.final_timeout_seconds
            first_frame_deadline = (
                min(deadline, self._clock() + self.WARM_FIRST_FRAME_TIMEOUT_SECONDS)
                if warm
                else deadline
            )
            latest_text = ""
            while self._clock() < deadline:
                limit = deadline if answered else first_frame_deadline
                if self._clock() >= limit:
                    break
                ws.settimeout(max(0.1, limit - self._clock()))
                raw = ws.recv()
                answered = True
                if not isinstance(raw, bytes):
                    raise DoubaoASRError("Doubao returned a non-binary WebSocket message")
                frame = _parse_server_frame(raw)
                if frame.message_type == _MSG_ERROR:
                    raise DoubaoASRError(f"Doubao ASR service error ({frame.error_code})")
                if frame.message_type != _MSG_FULL_SERVER_RESPONSE:
                    raise DoubaoASRError("Doubao returned an unexpected message type")
                payload = _decode_response_payload(frame.payload)
                code = _status_code(payload)
                if code not in _SUCCESS_CODES:
                    raise DoubaoASRError(f"Doubao ASR rejected the request ({code})")
                observed_text = _extract_text(payload)
                if observed_text:
                    latest_text = observed_text
                if frame.is_final:
                    if not latest_text.strip():
                        raise DoubaoASRError("Doubao returned no final transcript")
                    return DoubaoASRResult(
                        text=latest_text.strip(),
                        request_id=request_id,
                        latency_seconds=self._clock() - started,
                        audio_seconds=audio_seconds,
                        service_log_id=self._service_log_id(ws),
                    )
            raise DoubaoASRError("Timed out waiting for Doubao final transcript")
        except DoubaoASRError as exc:
            if may_retry():
                raise _RetryWithFreshConnection() from exc
            raise
        except Exception as exc:
            if may_retry():
                raise _RetryWithFreshConnection() from exc
            raise DoubaoASRError("Doubao ASR connection or transport failed") from exc
        finally:
            self._close(ws)

    def _request_payload(self) -> dict[str, Any]:
        return {
            "user": {"uid": "jarvis-shadow"},
            "audio": {
                "format": "pcm",
                "codec": "raw",
                "rate": self._config.sample_rate,
                "bits": 16,
                "channel": 1,
            },
            "request": {
                "model_name": "bigmodel",
                "enable_nonstream": True,
                "enable_itn": True,
                "enable_punc": True,
                "enable_ddc": True,
                "show_utterances": True,
                "result_type": "full",
            },
        }

    @staticmethod
    def _service_log_id(ws: Any) -> str:
        response = getattr(ws, "handshake_response", None)
        headers = getattr(response, "headers", {})
        if isinstance(headers, Mapping):
            value = headers.get("x-tt-logid") or headers.get("X-Tt-Logid") or ""
            return str(value)[:256]
        return ""

