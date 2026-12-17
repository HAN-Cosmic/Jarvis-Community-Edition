"""Generation-scoped speech ownership; canceled jobs never regain authority."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import dataclass, field


@dataclass(eq=False)
class SpeechSession:
    canceled: threading.Event = field(default_factory=threading.Event)
    playback_started: bool = False
    first_playback_at: float | None = None


class SpeechOutput:
    def __init__(self, stop_audio):
        self._lock = threading.RLock()
        self._current = None
        self._stop_audio = stop_audio

    def begin(self):
        with self._lock:
            if self._current is not None:
                self._current.canceled.set()
            self._stop_audio()
            session = SpeechSession()
            self._current = session
            return session

    def stop(self):
        with self._lock:
            if self._current is not None:
                self._current.canceled.set()
            self._current = None
            self._stop_audio()

    def current(self, session):
        with self._lock:
            return self._current is session and not session.canceled.is_set()

    def owns(self, session):
        """Ownership can survive worker failure, but never an explicit stop."""
        with self._lock:
            return self._current is session

    def cancel(self, session):
        with self._lock:
            session.canceled.set()
            if self._current is session:
                self._current = None
                self._stop_audio()

    @property
    def active(self):
        with self._lock:
            return self._current is not None and not self._current.canceled.is_set()

    def finish(self, session):
        with self._lock:
            if self._current is session:
                self._current = None

    @contextmanager
    def start_guard(self, session):
        """Serialize only playback admission, never its blocking drain."""
        with self._lock:
            yield self._current is session and not session.canceled.is_set()
