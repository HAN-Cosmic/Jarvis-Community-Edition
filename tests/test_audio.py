import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import audio  # noqa: E402
import main  # noqa: E402


class _FakeStream:
    def __init__(self, active_states):
        self._states = iter(active_states)

    @property
    def active(self):
        return next(self._states, False)


class AudioPlaybackTests(unittest.TestCase):
    def test_interruptible_playback_waits_for_hardware_stream_to_drain(self):
        fake_sd = mock.Mock()
        fake_sd.get_stream.return_value = _FakeStream([True, True, False])
        with (
            mock.patch.dict(sys.modules, {"sounddevice": fake_sd}),
            mock.patch.object(audio, "_device_output_samplerate", return_value=24000),
            mock.patch.object(audio.time, "sleep"),
        ):
            completed = audio.play_array(
                np.zeros(2400, dtype=np.float32),
                24000,
                stop_check=lambda: False,
            )
        self.assertTrue(completed)
        self.assertEqual(fake_sd.wait.call_count, 1)
        self.assertEqual(fake_sd.stop.call_count, 0)

    def test_canceled_audio_never_starts_or_stops_an_unrelated_stream(self):
        fake_sd = mock.Mock()
        fake_sd.get_stream.return_value = _FakeStream([True])
        with (
            mock.patch.dict(sys.modules, {"sounddevice": fake_sd}),
            mock.patch.object(audio, "_device_output_samplerate", return_value=24000),
        ):
            completed = audio.play_array(
                np.zeros(2400, dtype=np.float32),
                24000,
                stop_check=lambda: True,
            )
        self.assertFalse(completed)
        self.assertEqual(fake_sd.stop.call_count, 0)
        self.assertEqual(fake_sd.play.call_count, 0)
        self.assertEqual(fake_sd.wait.call_count, 0)

    def test_cancel_after_playback_started_stops_the_owned_audio(self):
        fake_sd = mock.Mock()
        fake_sd.get_stream.return_value = _FakeStream([True])
        checks = iter([False, True])
        with (
            mock.patch.dict(sys.modules, {"sounddevice": fake_sd}),
            mock.patch.object(audio, "_device_output_samplerate", return_value=24000),
        ):
            completed = audio.play_array(
                np.zeros(2400, dtype=np.float32), 24000,
                stop_check=lambda: next(checks),
            )
        self.assertFalse(completed)
        fake_sd.play.assert_called_once()
        fake_sd.stop.assert_called_once()
        fake_sd.wait.assert_not_called()


class ASRResamplerTests(unittest.TestCase):
    def _assistant(self):
        assistant = main.VoiceAssistant.__new__(main.VoiceAssistant)
        assistant.sample_rate = 48000
        assistant._asr_rate = 16000
        assistant._asr_resampler = None
        assistant.audio_queue = main.queue.Queue()
        return assistant

    def test_streaming_resampler_is_reused_across_contiguous_chunks(self):
        assistant = self._assistant()
        first = assistant._resample_for_asr(np.zeros(4800, dtype=np.float32))
        resampler = assistant._asr_resampler
        second = assistant._resample_for_asr(np.zeros(4800, dtype=np.float32))

        self.assertIsNotNone(resampler)
        self.assertIs(assistant._asr_resampler, resampler)
        # Streaming filters retain a small tail for the next chunk, so output
        # is intentionally a little shorter than the ideal 3200 samples here.
        self.assertGreater(len(first) + len(second), 2800)

    def test_clearing_queue_resets_resampler_history(self):
        assistant = self._assistant()
        assistant._resample_for_asr(np.ones(4800, dtype=np.float32))
        self.assertIsNotNone(assistant._asr_resampler)

        assistant._clear_queue()

        self.assertIsNone(assistant._asr_resampler)


if __name__ == "__main__":
    unittest.main()
