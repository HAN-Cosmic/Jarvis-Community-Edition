"""Small SenseVoice evaluator used by the isolated ASR comparison tool."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import numpy as np
import sherpa_onnx


@dataclass(frozen=True)
class SenseVoiceResult:
    text: str
    latency_seconds: float


class SenseVoiceShadowClient:
    def __init__(
        self,
        root: Path,
        *,
        recognizer: Any = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._clock = clock
        if recognizer is not None:
            self._recognizer = recognizer
            return
        model_dir = root / "models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2024-07-17"
        model = model_dir / "model.int8.onnx"
        tokens = model_dir / "tokens.txt"
        if not model.is_file() or not tokens.is_file():
            raise RuntimeError("SenseVoice model or tokens are missing")
        self._recognizer = sherpa_onnx.OfflineRecognizer.from_sense_voice(
            model=str(model),
            tokens=str(tokens),
            num_threads=2,
            use_itn=True,
            language="auto",
        )

    def transcribe_pcm(self, pcm_s16le: bytes) -> SenseVoiceResult:
        if not pcm_s16le or len(pcm_s16le) % 2:
            raise ValueError("Audio must contain complete 16-bit PCM samples")
        samples = np.frombuffer(pcm_s16le, dtype="<i2").astype(np.float32) / 32768.0
        started = self._clock()
        stream = self._recognizer.create_stream()
        stream.accept_waveform(16_000, samples.tolist())
        self._recognizer.decode_stream(stream)
        text = str(stream.result.text or "").strip()
        return SenseVoiceResult(text=text, latency_seconds=self._clock() - started)

