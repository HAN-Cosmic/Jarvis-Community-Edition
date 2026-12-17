"""Normalize model output for concise, natural text-to-speech."""

from __future__ import annotations

import re


_URL = re.compile(r"(?:https?://|www\.)[^\s<>()]+", re.IGNORECASE)
_MARKDOWN_LINK = re.compile(r"\[([^\]]+)\]\((?:https?://|www\.)[^)]+\)")


def clean_for_tts(text: str, max_chars: int = 500) -> str:
    text = _MARKDOWN_LINK.sub(r"\1", text or "")
    text = _URL.sub("链接", text)
    text = re.sub(r"[*`#>\-]+", "", text)
    text = re.sub(r"[\U0001f300-\U0001f9ff\u2600-\u26ff\u2700-\u27bf]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) <= max_chars:
        return text
    cut = text[:max_chars]
    last_period = max(
        cut.rfind("。"), cut.rfind("！"), cut.rfind("？"), cut.rfind(".")
    )
    return cut[: last_period + 1] if last_period > 100 else cut + "。"
