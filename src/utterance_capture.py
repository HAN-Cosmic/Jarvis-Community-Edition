"""VAD-gated in-memory capture for one complete command utterance."""

from __future__ import annotations

from collections import deque
import math
import threading
import uuid

import numpy as np


class SpeechGatedAudioBuffer:
    """Keep short preroll, then retain audio only after speech begins."""

    def __init__(
        self,
        sample_rate: int,
        *,
        preroll_seconds: float = 0.5,
        max_seconds: float = 20.0,
    ) -> None:
        self._preroll_limit = int(sample_rate * preroll_seconds)
        self._max_samples = int(sample_rate * max_seconds)
        self._preroll: deque[np.ndarray] = deque()
        self._chunks: deque[np.ndarray] = deque()
        self._preroll_size = self._size = 0
        self._started = False
        self.capture_id = uuid.uuid4().hex
        self.last_vad_positive_at = None
        self._timing_valid = True
        self._last_observed_at = None

    def feed(
        self,
        samples,
        *,
        speech_detected: bool,
        vad_available: bool = True,
        observed_at: float | None = None,
    ) -> None:
        chunk = np.asarray(samples, dtype=np.float32).reshape(-1).copy()
        if chunk.size == 0:
            return
        # Processing-time estimate, not an ADC timestamp or the actual last word.
        valid_time = (
            type(observed_at) in (int, float)
            and math.isfinite(observed_at) and observed_at >= 0
            and (self._last_observed_at is None or observed_at >= self._last_observed_at)
        )
        if not vad_available or not valid_time:
            self._timing_valid = False
            self.last_vad_positive_at = None
        elif self._timing_valid:
            self._last_observed_at = observed_at
            if speech_detected:
                self.last_vad_positive_at = observed_at
        if not vad_available:
            self.append(chunk)
            return
        if not self._started:
            self._preroll.append(chunk)
            self._preroll_size = self._trim(
                self._preroll, self._preroll_size + len(chunk), self._preroll_limit
            )
            if not speech_detected:
                return
            self._started = True
            self._chunks, self._preroll = self._preroll, self._chunks
            self._size, self._preroll_size = self._preroll_size, 0
        else:
            self._chunks.append(chunk)
            self._size += len(chunk)
        self._size = self._trim(self._chunks, self._size, self._max_samples)

    def append(self, samples) -> None:
        """Force-capture trusted pre-seeded audio such as verified barge-in."""
        chunk = np.asarray(samples, dtype=np.float32).reshape(-1).copy()
        if chunk.size == 0:
            return
        self._timing_valid = False
        self.last_vad_positive_at = None
        self._started = True
        self._preroll.clear()
        self._preroll_size = 0
        self._chunks.append(chunk)
        self._size = self._trim(self._chunks, self._size + len(chunk), self._max_samples)

    @staticmethod
    def _trim(chunks: deque[np.ndarray], total: int, limit: int) -> int:
        while chunks and total > limit:
            excess = total - limit
            if excess < len(chunks[0]):
                chunks[0] = chunks[0][excess:]
                return limit
            total -= len(chunks.popleft())
        return total

    def clear(self) -> None:
        self._preroll.clear()
        self._chunks.clear()
        self._preroll_size = self._size = 0
        self._started = False
        self.capture_id = uuid.uuid4().hex
        self.last_vad_positive_at = None
        self._last_observed_at = None
        self._timing_valid = True

    def __iter__(self):
        return iter(self._chunks)

    def __len__(self) -> int:
        return len(self._chunks)

    @property
    def sample_count(self) -> int:
        return self._size


class WakeHistory:
    """Bound standby and interruption history without rescanning every frame."""

    def __init__(self, limit: int):
        self._frames = deque()
        self._limit = limit
        self._samples = 0
        self._lock = threading.Lock()

    def append(self, frame):
        if not len(frame):
            return
        with self._lock:
            self._frames.append(frame)
            self._samples += len(frame)
            while self._samples > self._limit:
                self._samples -= len(self._frames.popleft())

    def clear(self):
        with self._lock:
            self._frames.clear()
            self._samples = 0

    def __iter__(self):
        with self._lock:
            return iter(tuple(self._frames))

    def __reversed__(self):
        with self._lock:
            return reversed(tuple(self._frames))
