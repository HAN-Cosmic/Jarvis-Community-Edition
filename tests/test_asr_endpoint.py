import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from asr_endpoint import (  # noqa: E402
    FALLBACK_SILENCE_SECONDS,
    MODEL_RULE1_SILENCE_SECONDS,
    MODEL_RULE2_SILENCE_SECONDS,
    online_endpoint_options,
    should_finalize_utterance,
)


class AsrEndpointTests(unittest.TestCase):
    def test_model_endpoint_preserves_natural_mandarin_pauses(self):
        options = online_endpoint_options()
        self.assertTrue(options["enable_endpoint_detection"])
        self.assertGreaterEqual(options["rule2_min_trailing_silence"], 1.3)
        self.assertGreater(options["rule1_min_trailing_silence"], 1.3)
        self.assertGreaterEqual(FALLBACK_SILENCE_SECONDS, 1.4)

    def test_fallback_requires_text_and_enough_silence(self):
        self.assertFalse(
            should_finalize_utterance(
                model_endpoint=False,
                recognition_result="请帮我检查",
                silence_duration=FALLBACK_SILENCE_SECONDS - 0.01,
            )
        )
        self.assertTrue(
            should_finalize_utterance(
                model_endpoint=False,
                recognition_result="请帮我检查",
                silence_duration=FALLBACK_SILENCE_SECONDS,
            )
        )
        self.assertFalse(
            should_finalize_utterance(
                model_endpoint=False,
                recognition_result="   ",
                silence_duration=10,
            )
        )

    def test_model_endpoint_wins_without_waiting_for_fallback(self):
        self.assertFalse(
            should_finalize_utterance(
                model_endpoint=True,
                recognition_result="打开谷歌浏览器然后",
                silence_duration=MODEL_RULE2_SILENCE_SECONDS - 0.01,
            )
        )
        self.assertTrue(
            should_finalize_utterance(
                model_endpoint=True,
                recognition_result="打开谷歌浏览器然后打开知乎",
                silence_duration=MODEL_RULE2_SILENCE_SECONDS,
            )
        )

    def test_empty_model_endpoint_uses_stricter_rule1_silence(self):
        self.assertFalse(
            should_finalize_utterance(
                model_endpoint=True,
                recognition_result="",
                silence_duration=MODEL_RULE1_SILENCE_SECONDS - 0.01,
            )
        )
        self.assertTrue(
            should_finalize_utterance(
                model_endpoint=True,
                recognition_result="",
                silence_duration=MODEL_RULE1_SILENCE_SECONDS,
            )
        )


if __name__ == "__main__":
    unittest.main()


def test_late_caption_can_use_confirmed_silence_but_never_shortens_voice_pause():
    args = dict(model_endpoint=True, recognition_result="今天怎么样", vad_available=True)
    assert should_finalize_utterance(**args, silence_duration=0.95, vad_silence=1.31)
    assert not should_finalize_utterance(**args, silence_duration=0.95, vad_silence=1.29)
    assert not should_finalize_utterance(**args, silence_duration=0.1, vad_silence=2)
    assert not should_finalize_utterance(**args, silence_duration=0.95, vad_silence=None)
    assert not should_finalize_utterance(**args, silence_duration=0.95, vad_silence=float("inf"))
    assert not should_finalize_utterance(**{**args, "vad_available": False},
                                         silence_duration=0.95, vad_silence=2)
    assert not should_finalize_utterance(**{**args, "model_endpoint": False},
                                         silence_duration=0.95, vad_silence=2)


def test_only_completed_vad_audio_can_credit_endpoint_lag():
    from asr_endpoint import CommandSilence

    clock = CommandSilence(16000)
    clock.advance(16000, True)
    assert clock.confirmed(1.2) is None
    clock.advance(4800, False)
    clock.complete(16000)
    clock.advance(16000, False)
    assert clock.confirmed(1.0) == 1.3
    assert clock.confirmed(0.4) < 0.71
    assert clock.confirmed(5.0) == 1.3
    clock.advance(960, True)
    assert clock.confirmed(2.0) is None
    clock.complete(16000)
    assert clock.confirmed(2.0) is None
    clock.advance(960, False)
    clock.complete(999999)
    assert clock.confirmed(1.5) is None


def test_fallback_only_credits_completed_audio_after_caption_stabilizes():
    args = dict(model_endpoint=False, recognition_result="How are you", vad_available=True,
                silence_duration=1.12, vad_silence=1.41, segment_complete=True)
    assert should_finalize_utterance(**args)
    for change in (dict(silence_duration=1.09), dict(vad_silence=1.39),
                   dict(vad_silence=float("inf")), dict(segment_complete=False),
                   dict(vad_available=False), dict(recognition_result=" ")):
        assert not should_finalize_utterance(**{**args, **change})
