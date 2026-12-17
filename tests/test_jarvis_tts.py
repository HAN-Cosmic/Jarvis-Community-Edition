import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from assistants.jarvis.tts import JarvisTTS  # noqa: E402
from assistants.jarvis import tts_piper, tts_zipvoice  # noqa: E402


class JarvisTTSRoutingTests(unittest.TestCase):
    def test_chinese_prefers_zipvoice(self):
        with (
            mock.patch("assistants.jarvis.tts_zipvoice.is_available", return_value=True),
            mock.patch("assistants.jarvis.tts_macos.is_available", return_value=True),
        ):
            backend = JarvisTTS._backend("你好，先生。")
        self.assertEqual(backend.__name__, "assistants.jarvis.tts_zipvoice")

    def test_chinese_falls_back_to_macos_voice(self):
        with (
            mock.patch("assistants.jarvis.tts_zipvoice.is_available", return_value=False),
            mock.patch("assistants.jarvis.tts_macos.is_available", return_value=True),
        ):
            backend = JarvisTTS._backend("你好，先生。")
        self.assertEqual(backend.__name__, "assistants.jarvis.tts_macos")

    def test_english_uses_piper(self):
        with mock.patch.object(tts_piper, "is_available", return_value=True):
            backend = JarvisTTS._backend("Good evening, sir.")
        self.assertEqual(backend.__name__, "assistants.jarvis.tts_piper")

    def test_voice_selection_across_local_installations(self):
        with tempfile.TemporaryDirectory() as directory:
            local = Path(directory) / "voice.onnx"
            legacy = Path(directory) / "legacy.onnx"
            with (
                mock.patch.object(tts_piper, "LOCAL_MODEL_PATH", str(local)),
                mock.patch.object(tts_piper, "LEGACY_MODEL_PATH", str(legacy)),
            ):
                self.assertTrue(JarvisTTS._backend("Hello").__name__.endswith("tts_macos"))
                legacy.touch()
                Path(str(legacy) + ".json").touch()
                self.assertEqual(tts_piper.model_path(), str(legacy))
                self.assertTrue(tts_piper.is_available())
                local.touch()
                self.assertFalse(tts_piper.is_available())
                Path(str(local) + ".json").touch()
                self.assertEqual(tts_piper.model_path(), str(local))
                self.assertTrue(tts_piper.is_available())
                self.assertFalse(tts_zipvoice.is_available())

    def test_zipvoice_uses_quality_steps_and_single_long_chunk(self):
        config = tts_zipvoice._generation_config([0.0], 24000, 8)
        self.assertEqual(config.num_steps, 8)
        self.assertAlmostEqual(config.speed, 0.82, places=5)
        self.assertEqual(config.extra["min_char_in_sentence"], "500")
        self.assertEqual(config.extra["max_char_in_sentence"], "500")

    def test_zipvoice_reply_uses_larger_sentence_batch(self):
        voice = JarvisTTS()
        with mock.patch(
            "assistants.jarvis.tts_zipvoice.is_available", return_value=True
        ):
            self.assertEqual(voice.batch_sentence_limit("中文回答。"), 20)

    def test_zipvoice_rejects_implausibly_short_audio(self):
        text = "这是一段必须完整播放的中文回答"
        expected = tts_zipvoice._estimate_duration(text)
        self.assertFalse(
            tts_zipvoice._duration_is_complete(
                text,
                expected * (tts_zipvoice.MIN_COMPLETE_DURATION_RATIO - 0.01),
            )
        )
        self.assertTrue(
            tts_zipvoice._duration_is_complete(
                text,
                expected * tts_zipvoice.MIN_COMPLETE_DURATION_RATIO,
            )
        )

    def test_failed_zipvoice_segment_falls_back_to_macos(self):
        voice = JarvisTTS()
        fallback = ([0.1, 0.2], 24000)
        with (
            mock.patch("assistants.jarvis.tts_zipvoice.is_available", return_value=True),
            mock.patch("assistants.jarvis.tts_zipvoice.synthesize_to_array", return_value=None),
            mock.patch("assistants.jarvis.tts_macos.synthesize_to_array", return_value=fallback) as macos,
        ):
            self.assertEqual(voice.synthesize_to_array("中文回答。"), fallback)
            macos.assert_called_once_with("中文回答。")


if __name__ == "__main__":
    unittest.main()
