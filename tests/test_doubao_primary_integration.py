import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import main  # noqa: E402


class FakeClient:
    def __init__(self, text="打开 YouTube", error=None):
        self.text = text
        self.error = error
        self.calls = 0

    def transcribe_pcm(self, _pcm):
        self.calls += 1
        if self.error:
            raise self.error
        return SimpleNamespace(text=self.text)


def assistant(client, *, verified=True):
    return SimpleNamespace(
        _final_asr_provider="doubao",
        _doubao_asr_client=client,
        _speaker_verified=verified,
        _verified_speaker_name="community" if verified else None,
        _asr_rate=16_000,
        _last_asr_needs_retry=False,
        _turn_id="turn-1",
        events=mock.Mock(),
    )


def audio():
    return [np.full(16_000, 0.1, dtype=np.float32)]


def test_verified_command_uses_only_doubao_final_text():
    client = FakeClient("打开 YouTube 搜索 Coldplay")
    target = assistant(client)
    selected = main.VoiceAssistant._refine_final_recognition(
        target, "错误的本地流式结果", audio()
    )
    assert selected == "打开 YouTube 搜索 Coldplay"
    assert target._last_asr_needs_retry is False
    assert client.calls == 1


def test_unverified_command_never_uploads_audio():
    client = FakeClient()
    target = assistant(client, verified=False)
    selected = main.VoiceAssistant._refine_final_recognition(
        target, "打开浏览器", audio()
    )
    assert selected == ""
    assert target._last_asr_needs_retry is True
    assert client.calls == 0


def test_doubao_failure_does_not_fallback_to_streaming_command():
    client = FakeClient(error=TimeoutError("offline"))
    target = assistant(client)
    selected = main.VoiceAssistant._refine_final_recognition(
        target, "关闭当前窗口", audio()
    )
    assert selected == ""
    assert target._last_asr_needs_retry is True
    assert client.calls == 1
