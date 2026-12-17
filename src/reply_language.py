"""Per-turn reply-language policy for the Jarvis voice interface."""

from __future__ import annotations

import re


_CHINESE_REPLY_PATTERNS = (
    r"用中文(?:回答|回复|说)?",
    r"请(?:用)?中文(?:回答|回复|说)?",
    r"中文回答",
    r"中文回复",
    r"说中文",
    r"(?:reply|respond|answer|speak)\s+in\s+chinese",
)


def wants_chinese_reply(text: str) -> bool:
    """Return True only for an explicit Chinese-response request this turn."""
    normalized = (text or "").strip().lower()
    return any(re.search(pattern, normalized, re.IGNORECASE) for pattern in _CHINESE_REPLY_PATTERNS)


def reply_language_instruction(text: str) -> str:
    if wants_chinese_reply(text):
        return "Reply in concise natural Simplified Chinese for this turn only."
    return "Reply in concise natural English. Do not use Chinese in this turn."
