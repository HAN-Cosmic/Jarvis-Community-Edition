"""Deterministic local replies for exact, standalone conversational intents."""

from __future__ import annotations

import re
from typing import Optional


IDENTITY_EN = "I'm Jarvis, your private voice assistant."
IDENTITY_ZH = "我是贾维斯，您的私人语音助手。"
WEATHER_EN = "Which city, sir? Live weather isn't connected yet."
WEATHER_ZH = "您想查哪个城市？目前还没有连接实时天气服务。"
_SOCIAL = (
    (("hello", "你好", "您好"), "Good to hear from you.", "您好。"),
    (("你在吗", "在吗", "are you there"), "I'm here, sir.", "我在，您说。"),
    (("能听见我吗", "听得到吗", "能听到吗", "能听到我吗", "can you hear me"),
     "Loud and clear, sir.", "听得见，您说。"),
    (("你好吗", "你今天怎么样", "how are you", "how are you today"),
     "Very well, thank you. And you?", "很好，谢谢。您呢？"),
    (("谢谢", "谢谢你", "thanks", "thank you"), "My pleasure.", "不客气。"),
)
_SOCIAL_REPLIES = {key: (en, zh) for keys, en, zh in _SOCIAL for key in keys}
DEFAULT_LOCAL_REPLIES = (IDENTITY_EN, WEATHER_EN, *(en for _, en, _ in _SOCIAL))
FIXED_LOCAL_REPLIES = (*DEFAULT_LOCAL_REPLIES, IDENTITY_ZH, WEATHER_ZH,
                       *(zh for _, _, zh in _SOCIAL))


def local_conversation_reply(text: str, *, chinese: bool = False) -> Optional[str]:
    phrase = " ".join((text or "").lower().split()).strip(" ，。！？,.!?")
    if chinese:
        for marker in ("请用中文回答", "用中文回答", "中文回答", "answer in chinese"):
            if phrase.startswith(marker) or phrase.endswith(marker):
                phrase = phrase.removeprefix(marker).removesuffix(marker).strip(" ，。！？,.!?")
                break
    reply = _SOCIAL_REPLIES.get(phrase)
    return reply[int(chinese)] if reply else None


_IDENTITY_QUERIES = {
    "你是谁",
    "你叫什么",
    "你叫什么名字",
    "你的名字是什么",
    "你是贾维斯吗",
    "介绍一下你自己",
    "介绍下你自己",
    "请介绍一下你自己",
    "自我介绍",
    "introduceyourself",
    "whoareyou",
}


def local_identity_reply(text: str, *, chinese: bool = False) -> Optional[str]:
    normalized = re.sub(r"[\s，。！？!?.,;；:：]+", "", text or "").lower()
    language_suffixes = ("用中文回答", "请用中文回答", "中文回答")
    is_identity = normalized in _IDENTITY_QUERIES or any(
        normalized == query + suffix
        for query in _IDENTITY_QUERIES
        for suffix in language_suffixes
    )
    if is_identity:
        if chinese:
            return IDENTITY_ZH
        return IDENTITY_EN
    return None


def local_weather_clarification(text: str, *, chinese: bool = False) -> Optional[str]:
    """Ask for missing location without pretending a live data source exists."""
    normalized = re.sub(r"[\s，。！？!?.,;；:：]+", "", text or "").lower()
    queries = {"今天天气怎么样", "今天的天气怎么样", "今天的天气如何", "今天天气如何", "whatstheweathertoday", "whatistheweathertoday"}
    suffixes = ("", "用中文回答", "请用中文回答", "中文回答")
    if not any(normalized == query + suffix for query in queries for suffix in suffixes):
        return None
    if chinese:
        return WEATHER_ZH
    return WEATHER_EN
