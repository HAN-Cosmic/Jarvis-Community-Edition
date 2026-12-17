from types import SimpleNamespace

import numpy as np

from src.final_asr_provider import transcribe_doubao_primary


class FakeClient:
    def __init__(self, text="打开 YouTube", error=None):
        self.text = text
        self.error = error
        self.calls = 0

    def transcribe_pcm(self, pcm):
        self.calls += 1
        if self.error:
            raise self.error
        assert isinstance(pcm, bytes)
        assert len(pcm) >= 3200
        return SimpleNamespace(text=self.text)


def voiced_audio(seconds=1.0):
    return [np.full(int(16_000 * seconds), 0.1, dtype=np.float32)]


def test_unverified_speaker_never_touches_cloud_client():
    client = FakeClient()
    outcome = transcribe_doubao_primary(
        client,
        voiced_audio(),
        sample_rate=16_000,
        speaker_verified=False,
    )
    assert outcome.needs_retry is True
    assert outcome.reason == "speaker_not_verified"
    assert client.calls == 0


def test_doubao_is_the_only_selected_final_text():
    client = FakeClient("打开 YouTube 搜索 Coldplay")
    outcome = transcribe_doubao_primary(
        client,
        voiced_audio(),
        sample_rate=16_000,
        speaker_verified=True,
    )
    assert outcome.text == "打开 YouTube 搜索 Coldplay"
    assert outcome.needs_retry is False
    assert outcome.reason == "doubao_primary"
    assert client.calls == 1


def test_provider_failure_has_no_local_fallback_text():
    client = FakeClient(error=TimeoutError("network unavailable"))
    outcome = transcribe_doubao_primary(
        client,
        voiced_audio(),
        sample_rate=16_000,
        speaker_verified=True,
    )
    assert outcome.text == ""
    assert outcome.needs_retry is True
    assert outcome.reason == "doubao_error"


def test_empty_or_control_character_transcript_fails_closed():
    for text in ("", "打开浏览器\x00立即执行"):
        client = FakeClient(text)
        outcome = transcribe_doubao_primary(
            client,
            voiced_audio(),
            sample_rate=16_000,
            speaker_verified=True,
        )
        assert outcome.text == ""
        assert outcome.needs_retry is True


def test_short_silent_or_wrong_rate_audio_never_reaches_provider():
    for chunks, rate in (
        ([np.zeros(1000, dtype=np.float32)], 16_000),
        ([np.zeros(16_000, dtype=np.float32)], 16_000),
        (voiced_audio(), 48_000),
    ):
        client = FakeClient()
        outcome = transcribe_doubao_primary(
            client,
            chunks,
            sample_rate=rate,
            speaker_verified=True,
        )
        assert outcome.needs_retry is True
        assert client.calls == 0
