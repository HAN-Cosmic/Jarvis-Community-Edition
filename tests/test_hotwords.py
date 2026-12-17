import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


class HotwordTests(unittest.TestCase):
    def test_code_switch_phrases_are_bounded_to_asr_hotwords(self):
        hotwords = (ROOT / "hotwords.txt").read_text(encoding="utf-8").splitlines()
        self.assertIn("ARTIFICIAL INTELLIGENCE NEWS :4.0", hotwords)
        self.assertIn("搜 索 ARTIFICIAL INTELLIGENCE NEWS :4.0", hotwords)

    def test_code_switch_phrases_are_not_global_text_rewrites(self):
        corrections = (ROOT / "text_corrections.txt").read_text(encoding="utf-8").lower()
        self.assertNotIn("fashion", corrections)
        self.assertNotIn("adfection", corrections)


if __name__ == "__main__":
    unittest.main()
