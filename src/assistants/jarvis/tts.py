#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Jarvis TTS — Piper 英音 + macOS 本地普通话回退

引擎: Piper (VITS)
Model: user-supplied Piper voice
"""

from threading import Event, Thread
import re

import numpy as np

from assistants.tts import AssistantTTS


class JarvisTTS(AssistantTTS):

    def __init__(self, config: dict = None):
        # 注入 assistants.json 的 tts_config（金属感后处理等）到引擎模块
        from assistants.jarvis import tts_piper
        tts_piper.configure(config or {})

    def warmup_async(self) -> None:
        Thread(target=self._warmup_zipvoice, daemon=True).start()

    @staticmethod
    def _warmup_zipvoice() -> None:
        from assistants.jarvis import tts_zipvoice
        try:
            tts_zipvoice.warmup()
        except Exception:
            # Warmup is an optimization only; synthesis retains its normal
            # ZipVoice -> macOS fallback path.
            pass

    def is_available(self) -> bool:
        from assistants.jarvis import tts_piper
        from assistants.jarvis import tts_macos
        return tts_piper.is_available() or tts_macos.is_available()

    @staticmethod
    def _backend(text: str):
        from assistants.jarvis import tts_macos, tts_piper, tts_zipvoice
        if re.search(r"[\u3400-\u9fff]", text):
            if tts_zipvoice.is_available():
                return tts_zipvoice
            if tts_macos.is_available():
                return tts_macos
        return tts_piper if tts_piper.is_available() else tts_macos

    def synthesize(self, text: str, output_path: str = None, **kwargs) -> str | None:
        backend = self._backend(text)
        result = backend.synthesize(text, output_path=output_path, **kwargs)
        if result is None and backend.__name__.endswith("tts_zipvoice"):
            from assistants.jarvis import tts_macos
            return tts_macos.synthesize(text, output_path=output_path, **kwargs)
        return result

    def synthesize_to_array(self, text: str, **kwargs) -> tuple[np.ndarray, int] | None:
        backend = self._backend(text)
        result = backend.synthesize_to_array(text, **kwargs)
        if result is None and backend.__name__.endswith("tts_zipvoice"):
            from assistants.jarvis import tts_macos
            return tts_macos.synthesize_to_array(text, **kwargs)
        return result

    def batch_sentence_limit(self, text: str) -> int:
        """Keep ZipVoice replies together to avoid per-chunk voice drift."""
        backend = self._backend(text)
        return 20 if backend.__name__.endswith("tts_zipvoice") else 4

    def synthesize_streaming(self, text: str, stop_event: Event = None,
                             volume: float = 1.5) -> bool:
        backend = self._backend(text)
        if not hasattr(backend, "synthesize_streaming"):
            result = backend.synthesize_to_array(text)
            if result is None or (stop_event and stop_event.is_set()):
                return False
            from audio import play_array
            audio_data, sample_rate = result
            return play_array(audio_data, sample_rate, volume=volume, blocking=True,
                              stop_check=stop_event.is_set if stop_event else None)
        succeeded = backend.synthesize_streaming(
            text, stop_event=stop_event, volume=volume,
        )
        if not succeeded and backend.__name__.endswith("tts_zipvoice"):
            from assistants.jarvis import tts_macos
            result = tts_macos.synthesize_to_array(text)
            if result is None or (stop_event and stop_event.is_set()):
                return False
            from audio import play_array
            audio_data, sample_rate = result
            return play_array(audio_data, sample_rate, volume=volume, blocking=True,
                              stop_check=stop_event.is_set if stop_event else None)
        return succeeded
