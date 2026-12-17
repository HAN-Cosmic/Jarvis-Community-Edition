"""Final-ASR provider boundary for speaker-authorized command audio."""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Optional

import numpy as np


@dataclass(frozen=True)
class FinalASROutcome:
    text: str
    needs_retry: bool
    reason: str
    duration_ms: int
    audio_ms: int
    error: str = ""


def _trim_speech(samples: np.ndarray, sample_rate: int) -> np.ndarray:
    if len(samples) < int(sample_rate * 0.2):
        raise ValueError("utterance audio too short")
    peak = float(np.max(np.abs(samples))) if len(samples) else 0.0
    threshold = max(0.003, peak * 0.04)
    voiced = np.flatnonzero(np.abs(samples) >= threshold)
    if not len(voiced):
        raise ValueError("utterance audio contains no speech")
    padding = int(sample_rate * 0.2)
    start = max(0, int(voiced[0]) - padding)
    end = min(len(samples), int(voiced[-1]) + padding + 1)
    return samples[start:end]


def transcribe_doubao_primary(
    client: Any,
    audio_chunks: Iterable[Any],
    *,
    sample_rate: int,
    speaker_verified: bool,
    clock: Callable[[], float] = time.monotonic,
) -> FinalASROutcome:
    """Return only Doubao's final transcript or a fail-closed retry outcome.

    The caller must prove full-command speaker verification before this
    function touches the cloud client. There is deliberately no local-text
    fallback because an ASR outage must not turn a lower-confidence partial
    transcript into a computer command.
    """
    started = clock()
    if not speaker_verified:
        return FinalASROutcome("", True, "speaker_not_verified", 0, 0)
    if client is None:
        return FinalASROutcome("", True, "provider_unavailable", 0, 0)
    try:
        chunks = [np.asarray(chunk, dtype=np.float32).reshape(-1) for chunk in audio_chunks]
        if not chunks:
            raise ValueError("utterance audio is missing")
        samples = _trim_speech(np.concatenate(chunks), sample_rate)
        if sample_rate != 16_000:
            raise ValueError("Doubao primary ASR requires 16 kHz audio")
        pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2").tobytes()
        result = client.transcribe_pcm(pcm)
        text = str(getattr(result, "text", "") or "").strip()
        if (
            not text
            or len(text) > 500
            or any(ord(char) < 32 and char not in "\n\t" for char in text)
        ):
            raise ValueError("provider returned an invalid transcript")
        return FinalASROutcome(
            text=text,
            needs_retry=False,
            reason="doubao_primary",
            duration_ms=round((clock() - started) * 1000),
            audio_ms=round(len(samples) * 1000 / sample_rate),
        )
    except Exception as exc:
        return FinalASROutcome(
            text="",
            needs_retry=True,
            reason="doubao_error",
            duration_ms=round((clock() - started) * 1000),
            audio_ms=0,
            error=str(exc)[:300],
        )

