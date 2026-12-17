import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import main  # noqa: E402


class DndModeTests(unittest.TestCase):
    def test_enter_dnd_forces_silent_standby_and_clears_audio_state(self):
        assistant = SimpleNamespace(
            is_awake=True,
            continuous_mode=True,
            _speaker_verified=True,
            _wake_speaker_verified=True,
            _verified_speaker_name="community",
            _wake_audio_buffer=[[1]],
            _utterance_audio_buffer=[[1]],
            _interrupt_openclaw_silent=mock.Mock(),
            visual=mock.Mock(),
            _clear_queue=mock.Mock(),
            _keyword_stream_reset_event=mock.Mock(),
            _complete_turn=mock.Mock(),
        )

        assistant._clear_voice_authorization = (
            lambda: main.VoiceAssistant._clear_voice_authorization(assistant)
        )

        main.VoiceAssistant.enter_dnd_mode(assistant)

        self.assertFalse(assistant.is_awake)
        self.assertFalse(assistant.continuous_mode)
        self.assertFalse(assistant._speaker_verified)
        self.assertFalse(assistant._wake_speaker_verified)
        self.assertIsNone(assistant._verified_speaker_name)
        self.assertEqual(assistant._wake_audio_buffer, [])
        self.assertEqual(assistant._utterance_audio_buffer, [])
        assistant._interrupt_openclaw_silent.assert_called_once_with()
        assistant.visual.clear_texts.assert_called_once_with()
        assistant.visual.hide_effects.assert_called_once_with()
        assistant._clear_queue.assert_called_once_with()
        assistant._keyword_stream_reset_event.set.assert_called_once_with()
        assistant._complete_turn.assert_called_once_with("dnd_entered")


if __name__ == "__main__":
    unittest.main()
