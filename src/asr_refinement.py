"""Selection policy for streaming ASR plus a final offline transcript."""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import SequenceMatcher


@dataclass(frozen=True)
class TranscriptChoice:
    text: str
    reason: str
    needs_retry: bool = False


def _normalized(text: str) -> str:
    return re.sub(r"[\s，。！？!?.,;:；]+", "", text or "").lower()


def _is_identity_question(text: str) -> bool:
    normalized = _normalized(text)
    if normalized in {"你是谁", "你叫什么", "你叫什么名字", "你是贾维斯吗"}:
        return True
    return normalized.endswith("whoareyou") and len(normalized) <= 24


def _script_profile(text: str) -> tuple[int, int]:
    normalized = _normalized(text)
    cjk = sum("\u3400" <= char <= "\u9fff" for char in normalized)
    latin = sum("a" <= char <= "z" for char in normalized)
    return cjk, latin


def choose_final_transcript(
    streaming: str,
    refined: str,
    *,
    streaming_is_command: bool = False,
    refined_is_command: bool = False,
    streaming_action_id: str | None = None,
    refined_action_id: str | None = None,
) -> TranscriptChoice:
    """Choose accuracy without allowing the second pass to break hotword commands."""
    streaming = (streaming or "").strip()
    refined = (refined or "").strip()
    if not streaming:
        return TranscriptChoice(refined, "streaming_empty")
    if not refined:
        return TranscriptChoice(streaming, "refiner_empty")
    if _normalized(streaming) == _normalized(refined):
        return TranscriptChoice(streaming, "models_agree")
    if _is_identity_question(streaming) or _is_identity_question(refined):
        return TranscriptChoice("你是谁", "recover_identity_question")
    if streaming_is_command and not refined_is_command:
        return TranscriptChoice(streaming, "preserve_streaming_command")
    if refined_is_command and not streaming_is_command:
        return TranscriptChoice(refined, "recover_refined_command")
    if streaming_is_command and refined_is_command:
        # The streaming pass is useful for recovering the intent prefix, but it
        # is often less accurate for user-authored payloads such as note text.
        # When both parsers resolve to the same bounded action, prefer the
        # complete-utterance transcript. Never merge strings heuristically: a
        # mismatch between action IDs could turn an ASR error into a different
        # computer operation, so fail closed and ask the user to repeat.
        if (
            streaming_action_id
            and refined_action_id
            and streaming_action_id != refined_action_id
        ):
            return TranscriptChoice("", "command_actions_disagree_retry", needs_retry=True)
        return TranscriptChoice(refined, "prefer_refined_same_command")

    # A very short second-pass result is usually clipped audio or residual
    # silence. Otherwise SenseVoice is preferred for ordinary conversational
    # text because it sees the complete utterance.
    streaming_len = len(_normalized(streaming))
    refined_len = len(_normalized(refined))
    if refined_len < 2 or refined_len < max(2, int(streaming_len * 0.45)):
        return TranscriptChoice(streaming, "refiner_suspiciously_short")

    similarity = SequenceMatcher(
        None, _normalized(streaming), _normalized(refined)
    ).ratio()
    if streaming_len >= refined_len + 2 and similarity >= 0.50:
        return TranscriptChoice(streaming, "refiner_lost_context")
    streaming_cjk, streaming_latin = _script_profile(streaming)
    refined_cjk, refined_latin = _script_profile(refined)
    cross_script_conflict = (
        streaming_cjk > streaming_latin and refined_latin > refined_cjk
    ) or (
        streaming_latin > streaming_cjk and refined_cjk > refined_latin
    )
    if (
        min(streaming_len, refined_len) >= 4
        and (similarity < 0.48 or (cross_script_conflict and similarity < 0.60))
    ):
        return TranscriptChoice("", "models_disagree_retry", needs_retry=True)
    return TranscriptChoice(refined, "prefer_complete_utterance")
