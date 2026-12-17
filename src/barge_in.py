"""Small state machine for collecting a speech turn during TTS playback."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional


@dataclass
class BargeInBuffer:
    """Collect one bounded speech segment without deciding who spoke."""

    min_speech_seconds: float = 0.55
    end_silence_seconds: float = 0.45
    max_segment_seconds: float = 8.0
    probe_interval_seconds: float = 0.8
    _chunks: list[Any] = field(default_factory=list, init=False)
    _started_at: Optional[float] = field(default=None, init=False)
    _last_speech_at: Optional[float] = field(default=None, init=False)
    _speech_seconds: float = field(default=0.0, init=False)
    _last_probe_at: Optional[float] = field(default=None, init=False)

    def reset(self) -> None:
        self._chunks.clear()
        self._started_at = None
        self._last_speech_at = None
        self._speech_seconds = 0.0
        self._last_probe_at = None

    def probe(self, now: float) -> Optional[list[Any]]:
        """Return a non-consuming snapshot once enough speech is available."""
        if self._speech_seconds < self.min_speech_seconds or not self._chunks:
            return None
        if (
            self._last_probe_at is not None
            and now - self._last_probe_at < self.probe_interval_seconds
        ):
            return None
        self._last_probe_at = now
        return list(self._chunks)

    def feed(
        self,
        chunk: Any,
        *,
        speech_detected: bool,
        now: float,
        chunk_seconds: float,
    ) -> Optional[list[Any]]:
        if self._started_at is None:
            if not speech_detected:
                return None
            self._started_at = now
            self._last_speech_at = now

        self._chunks.append(chunk)
        if speech_detected:
            self._last_speech_at = now
            self._speech_seconds += max(0.0, chunk_seconds)

        elapsed = now - self._started_at
        trailing_silence = now - (
            self._last_speech_at if self._last_speech_at is not None else now
        )
        reached_endpoint = (
            trailing_silence >= self.end_silence_seconds
            and self._speech_seconds >= self.min_speech_seconds
        )
        reached_limit = elapsed >= self.max_segment_seconds
        if not reached_endpoint and not reached_limit:
            return None

        chunks = list(self._chunks) if self._speech_seconds >= self.min_speech_seconds else []
        self.reset()
        return chunks
