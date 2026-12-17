from pathlib import Path

from src.sensevoice_shadow import SenseVoiceShadowClient


class FakeStream:
    def __init__(self):
        self.accepted = None
        self.result = type("Result", (), {"text": " 打开 Chrome "})()

    def accept_waveform(self, rate, samples):
        self.accepted = (rate, samples)


class FakeRecognizer:
    def __init__(self):
        self.stream = FakeStream()
        self.decoded = False

    def create_stream(self):
        return self.stream

    def decode_stream(self, stream):
        assert stream is self.stream
        self.decoded = True


def test_sensevoice_shadow_transcribes_pcm_with_fixed_rate():
    recognizer = FakeRecognizer()
    clock_values = iter([1.0, 1.25])
    client = SenseVoiceShadowClient(
        Path("."), recognizer=recognizer, clock=lambda: next(clock_values)
    )
    result = client.transcribe_pcm(b"\0\0" * 1600)
    assert result.text == "打开 Chrome"
    assert result.latency_seconds == 0.25
    assert recognizer.stream.accepted[0] == 16_000
    assert recognizer.decoded is True
