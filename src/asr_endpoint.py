"""Central endpoint policy for low-latency conversational ASR."""

from __future__ import annotations

import math


# Natural Mandarin commonly contains pauses close to one second. Shorter
# thresholds finalized clauses in the middle of a sentence during live use.
MODEL_RULE1_SILENCE_SECONDS = 1.8
MODEL_RULE2_SILENCE_SECONDS = 1.3
FALLBACK_SILENCE_SECONDS = 1.4
# A closed fixed command ("暂停播放", "打开网易云音乐") is complete the moment
# it is recognized: nothing the speaker adds can extend it into another entry of
# the fixed list. Waiting the full conversational pause only adds latency.
FAST_COMMAND_SILENCE_SECONDS = 0.7
# Families with no free-text slot. Search, song and dictation commands are
# open-ended, and "播放" is a prefix of "播放 <歌手> 的 <歌名>", so those keep
# the conversational thresholds.
_CLOSED_COMMAND_PREFIXES = ("open:", "volume:", "window:", "browser:site:")
_CLOSED_COMMAND_IDS = frozenset({"media:pause", "browser:back"})


def is_closed_command(action_id) -> bool:
    """Whether a routed action id denotes a command that cannot be extended."""
    if not isinstance(action_id, str):
        return False
    return action_id in _CLOSED_COMMAND_IDS or action_id.startswith(
        _CLOSED_COMMAND_PREFIXES
    )


def online_endpoint_options() -> dict:
    return {
        "enable_endpoint_detection": True,
        "rule1_min_trailing_silence": MODEL_RULE1_SILENCE_SECONDS,
        "rule2_min_trailing_silence": MODEL_RULE2_SILENCE_SECONDS,
        "rule3_min_utterance_length": 20.0,
    }


def should_finalize_utterance(
    *,
    model_endpoint: bool,
    recognition_result: str,
    silence_duration: float,
    closed_command: bool = False,
    vad_available: bool = False,
    vad_silence: float | None = None,
    segment_complete: bool = False,
) -> bool:
    """Return whether a streaming utterance is ready for downstream handling.

    ``closed_command`` only shortens the wait. It grants nothing: the caller
    still verifies the speaker and routes the final transcript afterwards.
    Without a working VAD, silence is inferred from decoder text alone, which
    is too coarse for the short threshold.
    """
    if (
        closed_command
        and vad_available
        and recognition_result.strip()
        and silence_duration >= FAST_COMMAND_SILENCE_SECONDS
    ):
        return True
    if model_endpoint:
        # The recognizer endpoint is evidence, not authority. Some acoustic
        # conditions produce a transient endpoint while a speaker is pausing or
        # stretching a syllable. Require independently observed trailing silence
        # before dispatching anything downstream.
        required_silence = (
            MODEL_RULE2_SILENCE_SECONDS
            if recognition_result.strip()
            else MODEL_RULE1_SILENCE_SECONDS
        )
        # A late decoder update is not new speech. Only credit the delay
        # when both detectors agree and the caption has stayed stable.
        if (vad_available and not closed_command and recognition_result.strip()
                and vad_silence is not None and math.isfinite(vad_silence)
                and silence_duration >= 0.9):
            return vad_silence >= required_silence
        return silence_duration >= required_silence
    # Without a decoder endpoint only credit a completed VAD segment, with
    # the full fallback pause in audio and a stable caption for at least 1.1s.
    if (segment_complete and vad_available and not closed_command
            and vad_silence is not None and math.isfinite(vad_silence)
            and silence_duration >= 1.1 and vad_silence >= FALLBACK_SILENCE_SECONDS):
        return bool(recognition_result.strip())
    return bool(recognition_result.strip()) and silence_duration >= FALLBACK_SILENCE_SECONDS


class CommandSilence:
    """Account for silence already observed before Silero closed a segment."""

    def __init__(self, rate):
        self.rate = rate
        self.samples = 0
        self.end = None
        self.last_active = 0
        self.active = False

    def advance(self, size, active):
        self.samples += size
        self.active = active
        if active:
            self.last_active = self.samples
            self.end = None

    def complete(self, end):
        # Discard stale segments, including those from a previous pause.
        if (not self.active and self.last_active and 0 < end <= self.samples
                and end >= self.last_active - self.rate * 0.3):
            self.end = end

    def confirmed(self, elapsed):
        if self.end is None or elapsed is None or not math.isfinite(elapsed) or elapsed < 0:
            return None
        # Neither processing stalls nor a queued audio burst may buy silence.
        return min((self.samples - self.end) / self.rate, elapsed + 0.3)
