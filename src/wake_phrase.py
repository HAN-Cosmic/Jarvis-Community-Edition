"""Exact wake-phrase matching for standby and active sessions."""

from __future__ import annotations


_IGNORED = "_ \t\r\n，。！？,!?."


def is_wake_only_phrase(text: str, keyword_aliases) -> bool:
    """Return true only when an utterance is exactly one configured wake alias."""
    normalized = "".join(
        char for char in (text or "").strip().lower() if char not in _IGNORED
    )
    if not normalized:
        return False
    aliases = {
        "".join(
            char for char in (alias or "").strip().lower() if char not in _IGNORED
        )
        for alias in keyword_aliases
    }
    return normalized in aliases

# Keep spoken prefixes mandatory even when ASR mixes English and Chinese.
WAKE_ALIASES = {
    key: tuple(
        f"{prefix} {name}"
        for prefix in prefixes
        for name in ("Jarvis", "Javis", "贾维斯")
    )
    for key, prefixes in (
        ("Hey_Jarvis", ("Hey", "嘿")),
        ("Hi_Jarvis", ("Hi", "嗨")),
    )
}
# SenseVoice returned these full homophones for Mandarin speech.
WAKE_ALIASES["Hi_Jarvis"] += ("海贾维斯", "海甲维斯")
WAKE_ALIASES["Hey_Jarvis"] += ("黑贾维斯", "黑甲维斯")
PERSONAL_WAKE_PHRASES = tuple(
    phrase for variants in WAKE_ALIASES.values() for phrase in variants
)


def match_personal_wake(text: str) -> str:
    for keyword, variants in WAKE_ALIASES.items():
        if is_wake_only_phrase(text, variants):
            return keyword
    return ""


def contradicts_live_wake(text: str) -> bool:
    """Veto observed confusions and mentions, never promote a new alias."""
    if match_personal_wake(text):
        return False
    compact = "".join(c for c in (text or "").lower() if c not in _IGNORED)
    # A decoder may misspell the name inside a longer sentence. Defer
    # those candidates to the completed, exact-match path.
    if len((text or "").split()) >= 4 or sum("\u4e00" <= c <= "\u9fff" for c in compact) > 5:
        return True
    # A quiet "Hey, Jarvis" was transcribed as "Ky, Jarvis" on this
    # device. Keep the full acoustic match, never accept this text alone.
    if compact == "kyjarvis":
        return False
    if compact in {"hitravis", "heytravis", "haytravis", "hicharles", "heycharles",
                   "hijohn", "heyjohn", "hithomas", "heythomas"}:
        return True
    return any(name in compact for name in ("jarvis", "javis", "jrvis", "贾维斯", "甲维斯"))
