import gzip
import json
import struct

import pytest

from src.doubao_asr import (
    DEFAULT_ENDPOINT,
    DEFAULT_RESOURCE_ID,
    DoubaoASRClient,
    DoubaoASRConfig,
    DoubaoASRError,
    _build_audio_request,
)


def _server_frame(payload, *, final=True):
    encoded = gzip.compress(json.dumps(payload).encode("utf-8"))
    flags = 0x2 if final else 0x0
    return bytes([0x11, 0x90 | flags, 0x11, 0x00]) + struct.pack(">I", len(encoded)) + encoded


class FakeWebSocket:
    def __init__(self, responses):
        self.responses = list(responses)
        self.sent = []
        self.closed = False
        self.handshake_response = type("Response", (), {"headers": {"x-tt-logid": "log-1"}})()

    def send_binary(self, data):
        self.sent.append(data)

    def settimeout(self, timeout):
        self.timeout = timeout

    def recv(self):
        return self.responses.pop(0)

    def close(self):
        self.closed = True


def test_client_uses_pinned_endpoint_resource_and_api_key_header():
    ws = FakeWebSocket([_server_frame({"code": 20000000, "result": {"text": "你好 Jarvis"}})])
    observed = {}

    def connector(url, **kwargs):
        observed["url"] = url
        observed.update(kwargs)
        return ws

    result = DoubaoASRClient("private-key", connector=connector).transcribe_pcm(b"\0\0" * 1600)
    assert result.text == "你好 Jarvis"
    assert observed["url"] == DEFAULT_ENDPOINT
    assert f"X-Api-Key: private-key" in observed["header"]
    assert f"X-Api-Resource-Id: {DEFAULT_RESOURCE_ID}" in observed["header"]
    assert ws.closed is True


def test_short_empty_and_oversized_audio_fail_before_connect():
    called = False

    def connector(*args, **kwargs):
        nonlocal called
        called = True

    client = DoubaoASRClient("private-key", connector=connector)
    for audio in (b"", b"\0\0" * 100, b"\0" * 3, b"\0\0" * (16_000 * 21)):
        with pytest.raises(DoubaoASRError):
            client.transcribe_pcm(audio)
    assert called is False


def test_unknown_endpoint_or_resource_is_rejected():
    with pytest.raises(DoubaoASRError, match="pinned"):
        DoubaoASRClient("key", config=DoubaoASRConfig(endpoint="wss://example.com"))
    with pytest.raises(DoubaoASRError, match="hourly resource"):
        DoubaoASRClient("key", config=DoubaoASRConfig(resource_id="volc.bigasr.sauc.duration"))


def test_malformed_or_text_server_message_fails_closed_and_closes():
    for response in ("text", b"bad"):
        ws = FakeWebSocket([response])
        client = DoubaoASRClient("private-key", connector=lambda *args, **kwargs: ws)
        with pytest.raises(DoubaoASRError):
            client.transcribe_pcm(b"\0\0" * 1600)
        assert ws.closed is True


def test_final_without_transcript_is_rejected():
    ws = FakeWebSocket([_server_frame({"code": 20000000, "result": {}})])
    client = DoubaoASRClient("private-key", connector=lambda *args, **kwargs: ws)
    with pytest.raises(DoubaoASRError, match="no final transcript"):
        client.transcribe_pcm(b"\0\0" * 1600)


def test_audio_frames_are_gzipped_and_final_frame_is_marked():
    normal = _build_audio_request(b"pcm", final=False)
    final = _build_audio_request(b"", final=True)
    assert normal[1] == 0x20
    assert final[1] == 0x22
    normal_size = struct.unpack(">I", normal[4:8])[0]
    assert gzip.decompress(normal[8 : 8 + normal_size]) == b"pcm"



# ── pre-opened connections ───────────────────────────────────────────────

_OK = {"code": 20000000, "result": {"text": "打开网易云音乐"}}
_AUDIO = b"\0\0" * 1600


class Clock:
    def __init__(self):
        self.now = 100.0

    def __call__(self):
        return self.now


class Connections:
    def __init__(self, *sockets):
        self.sockets = list(sockets)
        self.opened = []

    def __call__(self, url, **kwargs):
        ws = self.sockets.pop(0)
        if isinstance(ws, Exception):
            raise ws
        self.opened.append(ws)
        return ws


def test_prepare_only_performs_the_handshake_and_sends_nothing():
    ws = FakeWebSocket([_server_frame(_OK)])
    connections = Connections(ws)
    client = DoubaoASRClient("private-key", connector=connections)
    assert client.prepare() is True
    assert ws.sent == []
    assert ws.closed is False
    assert client.prepare() is True
    assert len(connections.opened) == 1


def test_transcription_reuses_the_prepared_connection_once():
    warm, fresh = FakeWebSocket([_server_frame(_OK)]), FakeWebSocket([_server_frame(_OK)])
    connections = Connections(warm, fresh)
    client = DoubaoASRClient("private-key", connector=connections)
    client.prepare()
    assert client.transcribe_pcm(_AUDIO).text == "打开网易云音乐"
    assert warm.closed and len(connections.opened) == 1
    # A connection carries exactly one utterance.
    assert client.transcribe_pcm(_AUDIO).text == "打开网易云音乐"
    assert connections.opened == [warm, fresh]


def test_prepare_failure_is_silent_and_transcription_still_connects():
    fresh = FakeWebSocket([_server_frame(_OK)])
    client = DoubaoASRClient(
        "private-key", connector=Connections(OSError("offline"), fresh)
    )
    assert client.prepare() is False
    assert client.transcribe_pcm(_AUDIO).text == "打开网易云音乐"


def test_stale_prepared_connection_is_closed_not_used():
    warm, fresh = FakeWebSocket([]), FakeWebSocket([_server_frame(_OK)])
    clock = Clock()
    client = DoubaoASRClient("private-key", connector=Connections(warm, fresh), clock=clock)
    client.prepare()
    clock.now += DoubaoASRClient.WARM_MAX_AGE_SECONDS + 0.1
    assert client.transcribe_pcm(_AUDIO).text == "打开网易云音乐"
    assert warm.closed and warm.sent == []
    assert fresh.sent


class DeadSocket(FakeWebSocket):
    def recv(self):
        raise ConnectionError("closed by peer")


class BrokenPipeSocket(FakeWebSocket):
    def send_binary(self, data):
        raise BrokenPipeError()


@pytest.mark.parametrize(
    "warm",
    [
        DeadSocket([]),
        BrokenPipeSocket([]),
        FakeWebSocket([_server_frame({"code": 45000001})]),
        FakeWebSocket([_server_frame({"code": 20000000, "result": {"text": ""}})]),
        FakeWebSocket(["text frame"]),
    ],
)
def test_any_early_failure_of_a_prepared_connection_falls_back_to_a_fresh_one(warm):
    fresh = FakeWebSocket([_server_frame(_OK)])
    client = DoubaoASRClient("private-key", connector=Connections(warm, fresh))
    client.prepare()
    assert client.transcribe_pcm(_AUDIO).text == "打开网易云音乐"
    assert warm.closed and fresh.closed


def test_fallback_failure_still_fails_closed():
    client = DoubaoASRClient(
        "private-key", connector=Connections(DeadSocket([]), DeadSocket([]))
    )
    client.prepare()
    with pytest.raises(DoubaoASRError):
        client.transcribe_pcm(_AUDIO)


def test_late_failure_of_a_prepared_connection_is_not_retried():
    clock = Clock()

    class SlowDeath(FakeWebSocket):
        def recv(self):
            clock.now += DoubaoASRClient.WARM_RETRY_BUDGET_SECONDS + 1
            raise ConnectionError("dropped mid-stream")

    connections = Connections(SlowDeath([]), FakeWebSocket([_server_frame(_OK)]))
    client = DoubaoASRClient("private-key", connector=connections, clock=clock)
    client.prepare()
    with pytest.raises(DoubaoASRError):
        client.transcribe_pcm(_AUDIO)
    assert len(connections.opened) == 1


def test_silent_prepared_connection_gets_a_short_first_frame_timeout():
    warm = DeadSocket([])
    client = DoubaoASRClient(
        "private-key", connector=Connections(warm, FakeWebSocket([_server_frame(_OK)]))
    )
    client.prepare()
    client.transcribe_pcm(_AUDIO)
    assert warm.timeout <= DoubaoASRClient.WARM_FIRST_FRAME_TIMEOUT_SECONDS


def test_discard_closes_the_prepared_connection_without_sending():
    warm, fresh = FakeWebSocket([]), FakeWebSocket([_server_frame(_OK)])
    connections = Connections(warm, fresh)
    client = DoubaoASRClient("private-key", connector=connections)
    client.prepare()
    client.discard()
    assert warm.closed and warm.sent == []
    client.discard()
    assert client.transcribe_pcm(_AUDIO).text == "打开网易云音乐"
    assert connections.opened == [warm, fresh]


def test_connection_finishing_after_discard_is_not_kept():
    late = FakeWebSocket([])
    fresh = FakeWebSocket([_server_frame(_OK)])
    holder = {}

    def connector(url, **kwargs):
        if "client" in holder and not holder.get("discarded"):
            holder["discarded"] = True
            holder["client"].discard()
            return late
        return fresh

    client = DoubaoASRClient("private-key", connector=connector)
    holder["client"] = client
    assert client.prepare() is False
    assert late.closed
    assert client.transcribe_pcm(_AUDIO).text == "打开网易云音乐"


def test_invalid_audio_never_consumes_or_opens_a_connection():
    warm = FakeWebSocket([_server_frame(_OK)])
    connections = Connections(warm)
    client = DoubaoASRClient("private-key", connector=connections)
    client.prepare()
    with pytest.raises(DoubaoASRError):
        client.transcribe_pcm(b"\0")
    assert warm.sent == [] and not warm.closed
