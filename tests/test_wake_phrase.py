import unittest

from src.wake_phrase import is_wake_only_phrase


class WakeOnlyPhraseTests(unittest.TestCase):
    def test_accepts_only_exact_configured_alias(self):
        aliases = ("贾维斯", "加维斯", "Jarvis")
        for text in ("贾维斯", "加维斯。", " JARVIS "):
            with self.subTest(text=text):
                self.assertTrue(is_wake_only_phrase(text, aliases))

    def test_rejects_commands_and_substrings(self):
        aliases = ("贾维斯", "Jarvis")
        for text in ("贾维斯打开浏览器", "hello Jarvis", "Jar", ""):
            with self.subTest(text=text):
                self.assertFalse(is_wake_only_phrase(text, aliases))


if __name__ == "__main__":
    unittest.main()
