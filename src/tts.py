#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
TTS 模块 - 统一语音合成入口

通过 AssistantTTS 抽象接口，将 TTS 能力委托给当前 Assistant 的实现。
调用 set_tts() 注入实例后，即可使用 text_to_speech_play() 等高层 API。
"""

import logging
import os
import threading
import time
from contextlib import contextmanager
from pathlib import Path

import audio
from assistants.tts import AssistantTTS, NullAssistantTTS

_env_file = Path(__file__).parent.parent / ".env"
if _env_file.exists():
    for line in _env_file.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip())

logger = logging.getLogger(__name__)

from local_responses import FIXED_LOCAL_REPLIES, DEFAULT_LOCAL_REPLIES
from speech_output import SpeechOutput, SpeechSession

_output = SpeechOutput(audio.stop_audio)
_assistant_tts: AssistantTTS = NullAssistantTTS()
_synthesis_lock = threading.Lock()
_scope = threading.local()
from community_profile import runtime_profile
_FIXED_CUES = frozenset({*FIXED_LOCAL_REPLIES, runtime_profile().address("Yes, sir?"), "I didn't catch that. Please say it again."})
_cue_cache = {}
_cue_lock = threading.Lock()


@contextmanager
def speech_scope(session):
    previous = getattr(_scope, "session", None)
    _scope.session = session
    try:
        yield
    finally:
        _scope.session = previous


def set_tts(tts_instance: AssistantTTS):
    global _assistant_tts
    with _cue_lock:
        _assistant_tts = tts_instance
        _cue_cache.clear()
    logger.info("TTS configured: %s", type(tts_instance).__name__)


def warm_wake_cue():
    """Prime the fixed cue without claiming playback or opening an output."""
    try:
        synthesize_for_session(runtime_profile().address("Yes, sir?"), SpeechSession())
    except Exception:
        logger.warning("Wake cue preheat unavailable; will retry on demand")


def warm_default_voice():
    """Prime only fixed English responses, always prioritizing the wake cue."""
    warm_wake_cue()
    for text in DEFAULT_LOCAL_REPLIES:
        if is_tts_playing():
            return
        try:
            synthesize_for_session(text, SpeechSession())
        except Exception:
            logger.warning("Local voice preheat unavailable; will retry on demand")
            return


def begin_speech_session():
    return _output.begin()


def speech_session_current(session):
    return _output.current(session)


def speech_session_owned(session):
    return _output.owns(session)


def finish_speech_session(session):
    _output.finish(session)


def is_tts_playing():
    return _output.active


def stop_tts():
    _output.stop()


def synthesize_for_session(text, session):
    # Backends are shared model instances, not independent worker processes.
    while not session.canceled.is_set():
        # Cached audio is immutable during playback. A long or canceled
        # generation must not hold up the next wake acknowledgement.
        with _cue_lock:
            if text in _cue_cache:
                return _cue_cache[text] if not session.canceled.is_set() else None
        if _synthesis_lock.acquire(timeout=0.05):
            try:
                if session.canceled.is_set():
                    return None
                with _cue_lock:
                    if text in _cue_cache:
                        return _cue_cache[text]
                    backend = _assistant_tts
                result = backend.synthesize_to_array(text)
                with _cue_lock:
                    if backend is not _assistant_tts or session.canceled.is_set():
                        return None
                    if result is not None and text in _FIXED_CUES:
                        _cue_cache[text] = result
                return result
            finally:
                _synthesis_lock.release()
    return None


def play_session_array(data, sample_rate, session, volume=1.5):
    submitted = False

    @contextmanager
    def playback_guard():
        nonlocal submitted
        with _output.start_guard(session) as admitted:
            if admitted:
                session.playback_started = True
            yield admitted
            # Drain cleanup reuses this guard. Only the first successful
            # submission represents the start of the segment.
            if admitted and not submitted:
                submitted = True
                if not audio.muted and session.first_playback_at is None:
                    session.first_playback_at = time.monotonic()

    return audio.play_array(
        data, sample_rate, volume=volume, blocking=True,
        stop_check=session.canceled.is_set,
        start_guard=playback_guard,
    )


def _clean_text_for_tts(text):
    import emoji
    return emoji.replace_emoji(text, "").strip()


_TTS_SENT_END = ".。！？!?；;…\n"


def _batch_sentences(text, max_sentences=4):
    batches, current, count = [], [], 0
    for character in text:
        current.append(character)
        if character in _TTS_SENT_END:
            count += 1
        if count >= max_sentences or len(current) >= 500:
            batches.append("".join(current))
            current, count = [], 0
    if current:
        batches.append("".join(current))
    return batches


def _play_prebuilt_voice_sync(name):
    voices_dir = Path(__file__).parent.parent / "data" / "voices"
    path = next((voices_dir / f"{name}{suffix}" for suffix in (".wav", ".mp3")
                 if (voices_dir / f"{name}{suffix}").is_file()), None)
    if path is None:
        return False
    session = begin_speech_session()
    try:
        completed = audio.play_audio_file(
            str(path), volume=1.0, blocking=True,
            stop_check=session.canceled.is_set,
            start_guard=lambda: _output.start_guard(session),
        )
        # A canceled acknowledgement must not start its fallback speech.
        return completed or session.canceled.is_set()
    finally:
        finish_speech_session(session)


def play_prebuilt_voice(name, fallback_text=None):
    if not _play_prebuilt_voice_sync(name) and fallback_text:
        text_to_speech_play(fallback_text)


def text_to_speech_play(text, speed=1.0, **kwargs):
    cleaned = _clean_text_for_tts(text or "")
    if not cleaned:
        return
    scoped = getattr(_scope, "session", None)
    session = scoped or begin_speech_session()
    try:
        if not _assistant_tts.is_available():
            return
        for batch in _batch_sentences(cleaned):
            result = synthesize_for_session(batch, session)
            if session.canceled.is_set():
                return
            if result is None:
                raise RuntimeError("Speech synthesis produced no audio")
            if not play_session_array(*result, session):
                return
    except Exception:
        logger.exception("Speech synthesis/playback failed")
    finally:
        if scoped is None:
            finish_speech_session(session)


def text_to_speech_play_streaming(text, stop_event=None, **kwargs):
    # All backends share the same cancelable output path, including fallbacks.
    cleaned = _clean_text_for_tts(text or "")
    if not cleaned:
        return
    session = begin_speech_session()
    def watch_cancel():
        while not session.canceled.wait(0.05):
            if stop_event is not None and stop_event.is_set():
                _output.cancel(session)
                return
            if not speech_session_current(session):
                return
    if stop_event is not None:
        if stop_event.is_set():
            session.canceled.set()
        else:
            threading.Thread(target=watch_cancel, daemon=True).start()
    try:
        for batch in _batch_sentences(cleaned):
            result = synthesize_for_session(batch, session)
            if session.canceled.is_set() or result is None:
                return
            if not play_session_array(*result, session):
                return
    finally:
        finish_speech_session(session)
