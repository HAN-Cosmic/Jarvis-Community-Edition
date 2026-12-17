"""Bounded corrections for known entities inside explicit computer intents."""

from __future__ import annotations

import re


_SEARCH_INTENT = re.compile(r"(?:搜索|搜一下|查找)", re.IGNORECASE)
_OPEN_YOUTUBE_COMMAND = re.compile(
    r"^(?P<prefix>(?:请)?(?:帮我)?(?:(?:(?:用|在)?(?:谷歌浏览器|chrome)(?:里)?打开)|"
    r"(?:打开|访问|进入))\s*)"
    r"(?:youtubetube|you\s+took|优兔|优突|优特)"
    r"(?P<suffix>[\s，。！？,.!?]*)$",
    re.IGNORECASE,
)
_OPENEN_AI_SEARCH = re.compile(
    r"(?P<intent>(?:搜索|搜一下|查找)\s*)openen\s+ai"
    r"(?P<suffix>[\s，。！？,.!?]*)$",
    re.IGNORECASE,
)

# These are complete payload phrases observed in accepted local recordings.
# Never add generic single-word substitutions here: this layer is allowed to
# recover a known entity phrase, not rewrite arbitrary user-authored queries.
_KNOWN_SEARCH_PAYLOADS = (
    (
        re.compile(
            r"(?<![A-Za-z])(?:edificial|adtificial|advisal)\s+"
            r"intelligence\s+news(?![A-Za-z])",
            re.IGNORECASE,
        ),
        "artificial intelligence news",
    ),
    (
        re.compile(
            r"(?<![A-Za-z])(?:open\s+airlast\s+news|"
            r"open\s+last\s+last\s+neu|open\s+air\s+last\s+nums)"
            r"(?![A-Za-z])",
            re.IGNORECASE,
        ),
        "OpenAI latest news",
    ),
)


def correct_known_search_entities(text: str) -> str:
    """Correct only full, observed entity phrases under a search intent."""
    if not text or not _SEARCH_INTENT.search(text):
        return text

    corrected = text
    for pattern, replacement in _KNOWN_SEARCH_PAYLOADS:
        corrected = pattern.sub(replacement, corrected)
    corrected = _OPENEN_AI_SEARCH.sub(
        lambda match: match.group("intent") + "OpenAI" + match.group("suffix"),
        corrected,
    )
    return corrected


def correct_known_action_entities(text: str) -> str:
    """Recover a fixed YouTube open action without enabling arbitrary aliases."""
    if not text:
        return text
    match = _OPEN_YOUTUBE_COMMAND.fullmatch(text)
    if match is None:
        return text
    return match.group("prefix") + "YouTube" + match.group("suffix")


def correct_known_entities(text: str) -> str:
    """Apply all intent-scoped entity corrections."""
    return correct_known_action_entities(correct_known_search_entities(text))
