"""AVAudioEngine voice-processing input with a sounddevice-compatible facade."""

from __future__ import annotations

import os
import subprocess
import threading
from pathlib import Path


class MacOSVoiceInputStream:
    def __init__(self, *, callback, samplerate: int = 48000, blocksize: int = 480):
        self.callback = callback
        self.samplerate = samplerate
        self.blocksize = blocksize
        self.active = False
        self._process: subprocess.Popen | None = None
        self._reader: threading.Thread | None = None
        self._stderr: threading.Thread | None = None
        self.ready_line = ""

    @staticmethod
    def executable_path() -> Path:
        return Path(__file__).resolve().parents[1] / ".tools" / "macos_voice_capture"

    @classmethod
    def available(cls) -> bool:
        path = cls.executable_path()
        return path.is_file() and os.access(path, os.X_OK)

    def start(self) -> None:
        if self.active:
            return
        if not self.available():
            raise RuntimeError("macOS voice-processing helper is not built")
        self._process = subprocess.Popen(
            [str(self.executable_path())],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        assert self._process.stderr is not None
        ready = self._process.stderr.readline().decode("utf-8", errors="replace").strip()
        self.ready_line = ready
        if not ready.startswith("READY "):
            self._process.terminate()
            raise RuntimeError(ready or "voice-processing helper exited before ready")
        self.active = True
        self._reader = threading.Thread(target=self._read_audio, daemon=True)
        self._stderr = threading.Thread(target=self._drain_stderr, daemon=True)
        self._reader.start()
        self._stderr.start()

    def _read_audio(self) -> None:
        import numpy as np

        assert self._process is not None and self._process.stdout is not None
        byte_count = self.blocksize * 4
        pending = bytearray()
        while self.active:
            chunk = self._process.stdout.read(byte_count - len(pending))
            if not chunk:
                break
            pending.extend(chunk)
            if len(pending) < byte_count:
                continue
            audio = np.frombuffer(pending, dtype=np.float32).copy().reshape(-1, 1)
            pending.clear()
            self.callback(audio, len(audio), None, None)
        self.active = False

    def _drain_stderr(self) -> None:
        assert self._process is not None and self._process.stderr is not None
        for _ in self._process.stderr:
            if not self.active:
                break

    def stop(self) -> None:
        self.active = False
        if self._process is not None and self._process.poll() is None:
            self._process.terminate()

    def close(self) -> None:
        self.stop()
        if self._process is not None:
            try:
                self._process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._process.kill()



class FreshInputStream(MacOSVoiceInputStream):
    """Re-enumerate CoreAudio devices without unloading the live TTS library."""

    def start(self) -> None:
        import sys
        if self.active:
            return
        # No voice processing, temporary audio files, inherited input or GUI.
        self._process = subprocess.Popen(
            [sys.executable, "-I", "-u", str(Path(__file__).with_name("fresh_input.py")),
             str(os.getpid()), str(self.samplerate), str(self.blocksize)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, bufsize=0,
        )
        self.active = True
        self._reader = threading.Thread(target=self._read_audio, daemon=True)
        self._reader.start()
