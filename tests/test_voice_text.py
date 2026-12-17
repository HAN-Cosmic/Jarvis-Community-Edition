import sys
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from voice_text import clean_for_tts  # noqa: E402


class VoiceTextTests(unittest.TestCase):
    def test_preserves_markdown_link_label_without_reading_url(self):
        result = clean_for_tts("请查看 [官方文档](https://example.com/docs)。")
        self.assertEqual(result, "请查看 官方文档。")

    def test_replaces_bare_urls_and_drops_markdown_and_emoji(self):
        result = clean_for_tts("**结果**：https://example.com/a?q=1 🚀")
        self.assertEqual(result, "结果：链接")

    def test_long_text_is_bounded_at_a_sentence_when_possible(self):
        text = "甲" * 120 + "。" + "乙" * 500
        result = clean_for_tts(text)
        self.assertLessEqual(len(result), 501)
        self.assertTrue(result.endswith("。"))


if __name__ == "__main__":
    unittest.main()
