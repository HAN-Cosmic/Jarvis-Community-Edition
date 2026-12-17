"""Exact local speech-stop intents; never an executable computer command."""

import re


STOP_PHRASES = frozenset({
    "停下", "停止", "别说了", "不要说了", "停止说话", "停止播报",
    "停止回答", "暂停说话", "安静", "退下", "stop", "stop speaking",
    "stop talking", "be quiet", "quiet", "cancel reply",
})


def is_speech_stop(text):
    if not isinstance(text, str) or len(text) > 80:
        return False
    normalized = re.sub(r"[\s，。！？,.!?;；]+", " ", text.casefold()).strip()
    if normalized in STOP_PHRASES:
        return True
    # Online bilingual recognizers may place spaces between Chinese characters.
    return normalized.replace(" ", "") in STOP_PHRASES


def authorized_speech_stop(samples, sample_rate, recognize, verify):
    if samples is None or sample_rate <= 0 or len(samples) < sample_rate * 0.1:
        return False
    # Local preview may select a stop intent, but cannot grant any authority.
    try:
        return is_speech_stop(recognize(samples)) and bool(verify(samples))
    except Exception:
        return False
