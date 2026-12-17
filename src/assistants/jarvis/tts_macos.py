#!/usr/bin/env python3
"""Local macOS speech backend."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile

import numpy as np
import soundfile as sf


VOICE = "Tingting"
RATE = 205


def is_available() -> bool:
    return shutil.which("say") is not None


def synthesize_to_array(text: str, **kwargs) -> tuple[np.ndarray, int] | None:
    del kwargs
    if not is_available() or not text or not text.strip():
        return None

    from assistants.jarvis import tts_piper

    with tempfile.TemporaryDirectory(prefix="jarvis-tts-") as directory:
        source = os.path.join(directory, "speech.aiff")
        voice = VOICE if re.search(r"[\u3400-\u9fff]", text) else "Samantha"
        result = subprocess.run(
            ["say", "-v", voice, "-r", str(RATE), "-o", source],
            input=text,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if result.returncode != 0 or not os.path.isfile(source):
            return None
        audio, sample_rate = sf.read(source, dtype="float32")

    if not audio.size:
        return None
    if audio.ndim > 1:
        audio = audio.mean(axis=1)
    audio, sample_rate = tts_piper._apply_metallic(audio, sample_rate)
    audio = tts_piper._normalize_for_playback(audio)
    return audio.astype(np.float32), sample_rate


def synthesize(text: str, output_path: str = None, **kwargs) -> str | None:
    result = synthesize_to_array(text, **kwargs)
    if result is None:
        return None
    audio, sample_rate = result
    if output_path is None:
        descriptor, output_path = tempfile.mkstemp(suffix=".wav")
        os.close(descriptor)
    sf.write(output_path, audio, sample_rate, subtype="PCM_16")
    return output_path

