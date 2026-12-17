import unittest

from src.barge_in import BargeInBuffer


class BargeInBufferTests(unittest.TestCase):
    def test_ignores_room_silence(self):
        buffer = BargeInBuffer()
        self.assertIsNone(
            buffer.feed([0.0], speech_detected=False, now=1.0, chunk_seconds=0.1)
        )

    def test_emits_after_speech_and_trailing_silence(self):
        buffer = BargeInBuffer(min_speech_seconds=0.2, end_silence_seconds=0.3)
        self.assertIsNone(
            buffer.feed([1], speech_detected=True, now=1.0, chunk_seconds=0.1)
        )
        self.assertIsNone(
            buffer.feed([2], speech_detected=True, now=1.1, chunk_seconds=0.1)
        )
        result = buffer.feed(
            [0], speech_detected=False, now=1.5, chunk_seconds=0.1
        )
        self.assertEqual(result, [[1], [2], [0]])

    def test_short_noise_is_discarded_at_limit(self):
        buffer = BargeInBuffer(min_speech_seconds=0.5, max_segment_seconds=1.0)
        buffer.feed([1], speech_detected=True, now=1.0, chunk_seconds=0.1)
        result = buffer.feed([0], speech_detected=False, now=2.1, chunk_seconds=0.1)
        self.assertEqual(result, [])

    def test_probe_exposes_speech_without_waiting_for_tts_silence(self):
        buffer = BargeInBuffer(min_speech_seconds=0.2, probe_interval_seconds=0.5)
        buffer.feed([1], speech_detected=True, now=1.0, chunk_seconds=0.1)
        buffer.feed([2], speech_detected=True, now=1.1, chunk_seconds=0.1)
        self.assertEqual(buffer.probe(1.1), [[1], [2]])
        self.assertIsNone(buffer.probe(1.2))
        self.assertEqual(buffer.probe(1.7), [[1], [2]])


if __name__ == "__main__":
    unittest.main()
