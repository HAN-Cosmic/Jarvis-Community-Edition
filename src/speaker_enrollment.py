"""Speaker-audio preparation and enrollment policy shared with the runtime.

The enrolled voiceprint is only comparable with a live command when both pass
through the same audio chain. Everything that shapes speaker audio or decides
what may enter the registry therefore lives here, and both ``main`` and
``scripts/enroll_speaker.py`` import it instead of keeping private copies.

Nothing in this module touches a microphone, a model file or the registry
path, so the policy can be tested without hardware.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import dataclass
from typing import Any, Iterable, Optional, Sequence

import numpy as np

# Runtime authorization threshold. Enrollment reports against it but never
# changes it: tuning needs measured genuine/impostor score distributions.
SPEAKER_THRESHOLD = 0.55

CAPTURE_SAMPLE_RATE = 48_000
SPEAKER_SAMPLE_RATE = 16_000
RESAMPLER_QUALITY = "HQ"

REGISTRY_VERSION = 2
MIN_SAMPLE_SECONDS = 1.2
MAX_SAMPLE_SECONDS = 20.0
MIN_PEAK = 0.02
MAX_CLIPPED_FRACTION = 0.001
MIN_ACCEPTED_SAMPLES = 6
# A sample scoring this low against the centroid of the others is not the same
# voice under comparable conditions (another talker, playback, heavy noise).
OUTLIER_SCORE_FLOOR = 0.40
PROMPT_TRAILING_SILENCE_SECONDS = 1.0
PROMPT_TIMEOUT_SECONDS = 12.0

# Sentences the user actually says to Jarvis: mixed Chinese/English, each long
# enough for a stable embedding, covering the fixed command list.
ENROLLMENT_PROMPTS: tuple[str, ...] = (
    "Jarvis，打开网易云音乐",
    "Jarvis，在谷歌搜索 OpenAI 的最新消息",
    "帮我打开谷歌浏览器，然后打开 YouTube",
    "Jarvis，把音量调低一点",
    "在网易云音乐播放王力宏的爱错",
    "Jarvis，介绍一下你自己",
    "Jarvis, what can you do for me today?",
    "Open Google Chrome and search for the weather",
    "暂停播放，然后把窗口最小化",
    "Jarvis，今天辛苦了，退下吧",
)


class EnrollmentError(RuntimeError):
    """Enrollment was refused; the existing registry is left untouched."""


def prepare_speaker_audio(samples: Any, sample_rate: int = SPEAKER_SAMPLE_RATE) -> np.ndarray:
    """Trim room silence around speech, keeping 300 ms of context.

    This is the exact shaping the runtime applies before extracting a command
    embedding, so enrollment must call it too.
    """
    audio = np.asarray(samples, dtype=np.float32).reshape(-1)
    if not audio.size:
        return audio
    magnitude = np.abs(audio)
    peak = float(np.partition(magnitude, -8)[-8] if audio.size >= 8 else magnitude.max())
    threshold = max(0.0025, peak * 0.035)
    voiced = np.flatnonzero(magnitude >= threshold)
    if not voiced.size:
        return audio
    # Ignore isolated clicks at either edge. Keep the entire interval
    # between sustained activity, including quiet syllables and pauses.
    span = max(1, int(sample_rate * 0.01))
    runs = np.flatnonzero(voiced[7:] - voiced[:-7] < span)
    if runs.size:
        voiced = voiced[runs[0]:runs[-1] + 8]
    padding = int(sample_rate * 0.3)
    start = max(0, int(voiced[0]) - padding)
    end = min(audio.size, int(voiced[-1]) + padding + 1)
    return audio[start:end]


def sample_rejection_reason(
    samples: Any, sample_rate: int = SPEAKER_SAMPLE_RATE
) -> Optional[str]:
    """Return why prepared audio is unfit for enrollment, or ``None``."""
    audio = np.asarray(samples, dtype=np.float32).reshape(-1)
    if not audio.size or not np.all(np.isfinite(audio)):
        return "invalid_audio"
    seconds = audio.size / sample_rate
    if seconds < MIN_SAMPLE_SECONDS:
        return "too_short"
    if seconds > MAX_SAMPLE_SECONDS:
        return "too_long"
    magnitude = np.abs(audio)
    if float(magnitude.max()) < MIN_PEAK:
        return "too_quiet"
    if float(np.mean(magnitude >= 0.99)) > MAX_CLIPPED_FRACTION:
        return "clipped"
    return None


class PromptCapture:
    """Collect one spoken prompt from already-resampled 16 kHz chunks.

    Mirrors the runtime's VAD-gated command buffer: 0.5 s of preroll, capture
    from the first speech chunk, stop after sustained trailing silence. Time
    is counted in samples so behaviour is deterministic.
    """

    def __init__(
        self,
        sample_rate: int = SPEAKER_SAMPLE_RATE,
        *,
        preroll_seconds: float = 0.5,
        trailing_silence_seconds: float = PROMPT_TRAILING_SILENCE_SECONDS,
        timeout_seconds: float = PROMPT_TIMEOUT_SECONDS,
    ) -> None:
        self._preroll_limit = int(sample_rate * preroll_seconds)
        self._silence_limit = int(sample_rate * trailing_silence_seconds)
        self._timeout = int(sample_rate * timeout_seconds)
        self._preroll: list[np.ndarray] = []
        self._chunks: list[np.ndarray] = []
        self._seen = 0
        self._silence = 0
        self._started = False
        self.done = False
        self.timed_out = False

    def feed(self, samples: Any, *, speech_detected: bool) -> bool:
        """Add a chunk; return ``True`` once the prompt is complete."""
        if self.done:
            return True
        chunk = np.asarray(samples, dtype=np.float32).reshape(-1).copy()
        if not chunk.size:
            return False
        self._seen += chunk.size
        if not self._started:
            self._preroll.append(chunk)
            total = sum(len(item) for item in self._preroll)
            while len(self._preroll) > 1 and total - len(self._preroll[0]) >= self._preroll_limit:
                total -= len(self._preroll.pop(0))
            if speech_detected:
                self._started = True
                self._chunks.extend(self._preroll)
                self._preroll.clear()
        else:
            self._chunks.append(chunk)
            self._silence = 0 if speech_detected else self._silence + chunk.size
            if self._silence >= self._silence_limit:
                self.done = True
        if not self.done and self._seen >= self._timeout:
            self.done = True
            self.timed_out = True
        return self.done

    def audio(self) -> np.ndarray:
        if not self._chunks:
            return np.zeros(0, dtype=np.float32)
        return np.concatenate(self._chunks)


def _unit(vector: Any, dim: Optional[int] = None) -> np.ndarray:
    value = np.asarray(vector, dtype=np.float64).reshape(-1)
    if not value.size or (dim is not None and value.size != dim):
        raise EnrollmentError("embedding has an unexpected dimension")
    if not np.all(np.isfinite(value)):
        raise EnrollmentError("embedding contains non-finite values")
    norm = float(np.linalg.norm(value))
    if norm <= 0.0:
        raise EnrollmentError("embedding has zero energy")
    return value / norm


@dataclass(frozen=True)
class EnrollmentResult:
    centroid: tuple[float, ...]
    sample_embeddings: tuple[tuple[float, ...], ...]
    leave_one_out_scores: tuple[float, ...]
    rejected_indexes: tuple[int, ...]

    @property
    def would_pass_runtime_threshold(self) -> int:
        return sum(score >= SPEAKER_THRESHOLD for score in self.leave_one_out_scores)


def _leave_one_out(units: Sequence[np.ndarray]) -> list[float]:
    total = np.sum(units, axis=0)
    scores = []
    for unit in units:
        rest = total - unit
        norm = float(np.linalg.norm(rest))
        scores.append(float(unit @ rest / norm) if norm > 0.0 else -1.0)
    return scores


def build_enrollment(embeddings: Iterable[Any]) -> EnrollmentResult:
    """Combine per-utterance embeddings into one voiceprint, or refuse.

    The centroid of unit-normalized embeddings is the enrolled voiceprint.
    Each sample is scored against the centroid of the *other* samples, which
    is what a live command sees; samples below ``OUTLIER_SCORE_FLOOR`` are
    dropped one at a time. Fewer than ``MIN_ACCEPTED_SAMPLES`` survivors means
    the recording session was not consistently one voice, and nothing is
    enrolled.
    """
    raw = list(embeddings)
    if len(raw) < MIN_ACCEPTED_SAMPLES:
        raise EnrollmentError("not enough samples to enroll")
    dim = np.asarray(raw[0]).reshape(-1).size
    units = [_unit(item, dim) for item in raw]
    kept = list(range(len(units)))
    rejected: list[int] = []
    while True:
        scores = _leave_one_out([units[index] for index in kept])
        worst = min(range(len(scores)), key=scores.__getitem__)
        if scores[worst] >= OUTLIER_SCORE_FLOOR:
            break
        rejected.append(kept.pop(worst))
        if len(kept) < MIN_ACCEPTED_SAMPLES:
            raise EnrollmentError("samples are not consistently the same voice")
    centroid = _unit(np.sum([units[index] for index in kept], axis=0))
    return EnrollmentResult(
        centroid=tuple(float(value) for value in centroid),
        sample_embeddings=tuple(
            tuple(float(value) for value in units[index]) for index in kept
        ),
        leave_one_out_scores=tuple(round(score, 4) for score in scores),
        rejected_indexes=tuple(sorted(rejected)),
    )


def registry_entry(result: EnrollmentResult, *, name: str, timestamp_ms: int) -> dict:
    """Serializable registry record. Holds embeddings only, never audio."""
    return {
        "name": name,
        "timestamp": int(timestamp_ms),
        "embedding": list(result.centroid),
        "sample_embeddings": [list(item) for item in result.sample_embeddings],
        "enrollment": {
            "version": REGISTRY_VERSION,
            "samples": len(result.sample_embeddings),
            "capture": (
                f"{CAPTURE_SAMPLE_RATE}->{SPEAKER_SAMPLE_RATE} soxr {RESAMPLER_QUALITY}"
            ),
            "leave_one_out_scores": list(result.leave_one_out_scores),
        },
    }


def valid_registry_embedding(entry: Any, dim: int) -> Optional[list[float]]:
    """Return a stored voiceprint only if it is well formed for this model."""
    if not isinstance(entry, dict):
        return None
    values = entry.get("embedding")
    if not isinstance(values, list) or len(values) != dim:
        return None
    if not all(type(value) in (int, float) and math.isfinite(value) for value in values):
        return None
    if not any(values):
        return None
    return [float(value) for value in values]


def write_registry(path: str, entries: list[dict]) -> None:
    """Replace the registry atomically so a crash cannot leave it half-written."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=directory, prefix=".speakers-", suffix=".tmp")
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(entries, handle, indent=2)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
