import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import main  # noqa: E402


class SpeakerFailClosedTests(unittest.TestCase):
    def assistant(self, **overrides):
        values = {
            "_speaker_enabled": True,
            "_speaker_extractor": None,
            "_speaker_manager": None,
            "_asr_rate": 16000,
            "_refresh_speaker_verification": mock.Mock(return_value="ready"),
            "events": mock.Mock(),
        }
        values.update(overrides)
        return SimpleNamespace(**values)

    @mock.patch.object(main, "_load_speakers", return_value=[{"name": "community"}])
    def test_wake_rejects_when_verifier_is_not_ready(self, _load):
        assistant = self.assistant()
        self.assertFalse(
            main.VoiceAssistant._verify_speaker_on_wake(
                assistant, [0.1] * 3200, stage="command"
            )
        )

    def test_disabled_security_gate_does_not_mean_authorized(self):
        assistant = self.assistant(_speaker_enabled=False)
        self.assertFalse(
            main.VoiceAssistant._verify_speaker_on_wake(
                assistant, [0.1] * 3200, stage="command"
            )
        )

    @mock.patch.object(main, "_check_speaker_model", return_value=False)
    @mock.patch.object(main, "_load_speakers", return_value=[{"name": "community"}])
    def test_missing_model_keeps_mandatory_gate_enabled(self, _load, _model):
        assistant = self.assistant()
        main.VoiceAssistant._init_speaker_verification(assistant)
        self.assertTrue(assistant._speaker_enabled)
        self.assertFalse(
            main.VoiceAssistant._verify_speaker_on_wake(
                assistant, [0.1] * 3200, stage="command"
            )
        )

    @mock.patch.object(main, "_create_speaker_extractor", return_value=None)
    @mock.patch.object(main, "_check_speaker_model", return_value=True)
    @mock.patch.object(main, "_load_speakers", return_value=[{"name": "community"}])
    def test_extractor_failure_keeps_mandatory_gate_enabled(
        self, _load, _model, _extractor
    ):
        assistant = self.assistant()
        main.VoiceAssistant._init_speaker_verification(assistant)
        self.assertTrue(assistant._speaker_enabled)
        self.assertIsNone(assistant._speaker_extractor)

    @mock.patch.object(main.os.path, "exists", return_value=True)
    @mock.patch.object(main, "_create_speaker_manager")
    @mock.patch.object(main, "_create_speaker_extractor")
    @mock.patch.object(main, "_check_speaker_model", return_value=True)
    @mock.patch.object(
        main,
        "_load_speakers",
        return_value=[
            {
                "name": "community",
                "wav_file": "community.wav",
                "embedding": [0.1, 0.2, 0.3],
            }
        ],
    )
    def test_zero_loaded_embeddings_keeps_gate_closed(
        self, _load, _model, extractor_factory, manager_factory, _exists
    ):
        extractor_factory.return_value = SimpleNamespace(dim=3)
        manager_factory.return_value = mock.Mock(add=mock.Mock(return_value=False))
        assistant = self.assistant()
        main.VoiceAssistant._init_speaker_verification(assistant)
        self.assertTrue(assistant._speaker_enabled)
        self.assertIsNone(assistant._speaker_manager)

    @mock.patch.object(
        main,
        "_verify_speaker",
        return_value=(True, "community", float("nan")),
    )
    @mock.patch.object(main, "_load_speakers", return_value=[{"name": "community"}])
    def test_nonfinite_speaker_score_is_rejected(self, _load, _verify):
        assistant = self.assistant(
            _speaker_extractor=object(),
            _speaker_manager=object(),
        )
        self.assertFalse(
            main.VoiceAssistant._verify_speaker_on_wake(
                assistant, [0.1] * 3200, stage="command"
            )
        )


if __name__ == "__main__":
    unittest.main()
