import unittest

import numpy as np

from src.utterance_capture import SpeechGatedAudioBuffer


class SpeechGatedAudioBufferTests(unittest.TestCase):
    def test_discards_long_waiting_silence_but_keeps_preroll(self):
        buffer = SpeechGatedAudioBuffer(100, preroll_seconds=0.5, max_seconds=3)
        for _ in range(20):
            buffer.feed(np.zeros(10), speech_detected=False)
        self.assertEqual(buffer.sample_count, 0)
        buffer.feed(np.ones(10), speech_detected=True)
        self.assertEqual(buffer.sample_count, 50)

    def test_keeps_trailing_audio_after_speech_starts(self):
        buffer = SpeechGatedAudioBuffer(100, preroll_seconds=0.2, max_seconds=3)
        buffer.feed(np.zeros(10), speech_detected=False)
        buffer.feed(np.ones(10), speech_detected=True)
        buffer.feed(np.zeros(10), speech_detected=False)
        self.assertEqual(buffer.sample_count, 30)

    def test_clear_removes_preroll_and_started_state(self):
        buffer = SpeechGatedAudioBuffer(100)
        buffer.feed(np.ones(10), speech_detected=True)
        buffer.clear()
        buffer.feed(np.zeros(10), speech_detected=False)
        self.assertEqual(buffer.sample_count, 0)

    def test_vad_unavailable_falls_back_to_bounded_capture(self):
        buffer = SpeechGatedAudioBuffer(100, max_seconds=1)
        for _ in range(20):
            buffer.feed(np.ones(10), speech_detected=False, vad_available=False)
        self.assertEqual(buffer.sample_count, 100)

    def test_forced_append_supports_verified_barge_in_preseed(self):
        buffer = SpeechGatedAudioBuffer(100)
        buffer.append(np.ones(25))
        self.assertEqual(buffer.sample_count, 25)


if __name__ == "__main__":
    unittest.main()


def test_partial_trim_and_forced_capture_keep_exact_sample_counts():
    buffer = SpeechGatedAudioBuffer(10, preroll_seconds=.5, max_seconds=1)
    buffer.feed(np.arange(4), speech_detected=False)
    buffer.feed(np.arange(4, 7), speech_detected=True)
    assert buffer.sample_count == 5
    buffer.feed(np.arange(7, 16), speech_detected=False)
    assert buffer.sample_count == 10
    np.testing.assert_array_equal(np.concatenate(list(buffer)), np.arange(6, 16))
    buffer.append(np.arange(16, 32))
    assert buffer.sample_count == 10
    np.testing.assert_array_equal(np.concatenate(list(buffer)), np.arange(22, 32))
    buffer.clear()
    assert buffer.sample_count == 0
    buffer.feed(np.ones(2), speech_detected=False)
    buffer.append(np.ones(3))
    assert buffer.sample_count == 3


def test_wake_history_drops_whole_frames_and_forgets_on_reset():
    from src.utterance_capture import WakeHistory

    history = WakeHistory(10)
    for size in (3, 4, 5):
        history.append(np.ones(size, dtype=np.float32))
    assert [len(frame) for frame in history] == [4, 5]
    assert [len(frame) for frame in reversed(history)] == [5, 4]
    history.clear()
    history.append(np.ones(10, dtype=np.float32))
    assert [len(frame) for frame in history] == [10]
    history.append(np.ones(11, dtype=np.float32))
    assert not tuple(history)
