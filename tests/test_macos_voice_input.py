import unittest
from pathlib import Path
from unittest import mock

from src.macos_voice_input import MacOSVoiceInputStream


class MacOSVoiceInputStreamTests(unittest.TestCase):
    def test_available_requires_executable_file(self):
        with mock.patch.object(
            MacOSVoiceInputStream, "executable_path", return_value=Path("/missing")
        ):
            self.assertFalse(MacOSVoiceInputStream.available())

    def test_constructor_does_not_start_external_process(self):
        with mock.patch("src.macos_voice_input.subprocess.Popen") as popen:
            stream = MacOSVoiceInputStream(callback=lambda *_: None)
            self.assertFalse(stream.active)
            popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
