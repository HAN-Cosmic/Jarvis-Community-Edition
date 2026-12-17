import unittest
import json
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parents[1]


class SingleJarvisRuntimeTests(unittest.TestCase):
    def test_runtime_does_not_depend_on_generated_global_keywords(self):
        main_source = (PROJECT_DIR / "src" / "main.py").read_text(encoding="utf-8")
        self.assertNotIn('"keywords", "global.txt"', main_source)
        self.assertIn('"keywords", "jarvis.txt"', main_source)

    def test_waiting_feedback_cannot_self_trigger_wake_word(self):
        main_source = (PROJECT_DIR / "src" / "main.py").read_text(encoding="utf-8")
        self.assertNotIn('play_sound("waiting")', main_source)

    def test_wake_feedback_stays_local_and_never_blocks_capture(self):
        main_source = (PROJECT_DIR / "src" / "main.py").read_text(encoding="utf-8")
        self.assertNotIn("voice-assistant-wake-up-", main_source)
        self.assertIn('self.visual.show_ai_text("Listening…")', main_source)
        self.assertNotIn('play_prebuilt_voice("wake", _random_wake_line())', main_source)

    def test_follow_up_stays_active_until_exit_or_timeout(self):
        config = json.loads(
            (PROJECT_DIR / "assistants.json").read_text(encoding="utf-8")
        )
        jarvis = config["assistants"][0]
        self.assertIs(jarvis["continuous_follow_up"], True)
        self.assertIn("可以了，退下吧", jarvis["exit_keywords"])
        main_source = (PROJECT_DIR / "src" / "main.py").read_text(encoding="utf-8")
        self.assertIn("self._finish_voice_turn()", main_source)
        self.assertIn("Authorization is per command", main_source)

    def test_wake_verification_never_mutates_enrolled_voiceprint(self):
        main_source = (PROJECT_DIR / "src" / "main.py").read_text(encoding="utf-8")
        self.assertNotIn("_update_speaker_progressive", main_source)

    def test_short_wake_failure_defers_to_full_command_verification(self):
        main_source = (PROJECT_DIR / "src" / "main.py").read_text(encoding="utf-8")
        self.assertIn('stage="command"', main_source)
        self.assertIn('"turn.authorization_rejected"', main_source)
        self.assertNotIn('self._complete_turn("speaker_rejected")', main_source)
        self.assertIn(
            '"I couldn\'t verify your voice. Please say it again."', main_source
        )
        self.assertIn("self.visual.show_ai_text(retry_voice_message)", main_source)
        self.assertNotIn("text_to_speech_play(retry_voice_message)", main_source)
        self.assertNotIn("[声纹] 唤醒被拒绝: 未通过声纹验证", main_source)

    def test_repeated_wake_word_in_active_session_is_acknowledged_not_executed(self):
        main_source = (PROJECT_DIR / "src" / "main.py").read_text(encoding="utf-8")
        self.assertIn("is_wake_only_phrase(", main_source)
        self.assertIn('"wake.reacknowledged"', main_source)
        self.assertIn('self.visual.show_ai_text("Listening…")', main_source)
        self.assertIn('self._complete_turn("standby")', main_source)

    def test_every_recovery_path_clears_authorization_and_turn_state(self):
        main_source = (PROJECT_DIR / "src" / "main.py").read_text(encoding="utf-8")
        self.assertIn('self._reset_to_standby("audio_stall_recovery")', main_source)
        self.assertIn('self._reset_to_standby("audio_recovery")', main_source)

    def test_unverified_partial_transcript_is_not_shown_on_hud(self):
        main_source = (PROJECT_DIR / "src" / "main.py").read_text(encoding="utf-8")
        self.assertIn("if self._speaker_verified:", main_source)
        self.assertNotIn(
            "if not self._speaker_enabled or self._speaker_verified:",
            main_source,
        )

    def test_wake_uses_hud_without_playing_into_the_live_recognizer(self):
        main_source = (PROJECT_DIR / "src" / "main.py").read_text(encoding="utf-8")
        wake_path = main_source.split("self._begin_turn(result)", 1)[1].split(
            "# Track actual voice activity", 1
        )[0]
        self.assertIn('self.visual.show_ai_text("Listening…")', wake_path)
        self.assertNotIn("acknowledge_wake_async", wake_path)
        self.assertNotIn("text_to_speech_play", wake_path)

    def test_local_shutdown_stops_runtime_instead_of_only_entering_standby(self):
        main_source = (PROJECT_DIR / "src" / "main.py").read_text(encoding="utf-8")
        self.assertIn('elif self.path == "/shutdown":', main_source)
        self.assertIn("target=_assistant_instance.shutdown_runtime", main_source)
        self.assertIn("def shutdown_runtime(self):", main_source)
        self.assertIn("self.stop_event.set()", main_source)

    def test_idle_resampling_reuses_filter_state(self):
        main_source = (PROJECT_DIR / "src" / "main.py").read_text(encoding="utf-8")
        self.assertIn('_soxr.ResampleStream(', main_source)
        self.assertIn('stream.resample_chunk(samples, last=False)', main_source)


if __name__ == "__main__":
    unittest.main()
