import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from local_responses import local_identity_reply  # noqa: E402
from reply_language import reply_language_instruction, wants_chinese_reply  # noqa: E402


class ReplyLanguageTests(unittest.TestCase):
    def test_chinese_input_does_not_implicitly_request_chinese_reply(self):
        self.assertFalse(wants_chinese_reply("打开谷歌浏览器"))
        self.assertIn("Do not use Chinese", reply_language_instruction("你是谁"))

    def test_explicit_chinese_request_applies_to_current_turn(self):
        self.assertTrue(wants_chinese_reply("请用中文回答，你是谁"))
        self.assertTrue(wants_chinese_reply("respond in Chinese"))

    def test_identity_defaults_to_english(self):
        self.assertEqual(
            local_identity_reply("你是谁"),
            "I'm Jarvis, your private voice assistant.",
        )

    def test_identity_uses_chinese_only_when_requested(self):
        self.assertEqual(
            local_identity_reply("你是谁，用中文回答", chinese=True),
            "我是贾维斯，您的私人语音助手。",
        )


if __name__ == "__main__":
    unittest.main()
