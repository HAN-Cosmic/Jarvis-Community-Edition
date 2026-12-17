from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from macos_helper import resolve_accessibility_helper_path  # noqa: E402


class MacOSHelperPathTests(unittest.TestCase):
    def test_prefers_exact_installed_helper_authorized_by_tcc(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            installed = root / "Applications" / "Jarvis Accessibility Helper.app" / "Contents" / "MacOS" / "JarvisAccessibilityHelper"
            project = root / "project"
            installed.parent.mkdir(parents=True)
            installed.touch()

            result = resolve_accessibility_helper_path(
                project_root=project,
                installed_helper=installed,
            )

            self.assertEqual(result, installed)

    def test_falls_back_to_project_build_when_not_installed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            project = root / "project"
            installed = root / "Applications" / "missing-helper"

            result = resolve_accessibility_helper_path(
                project_root=project,
                installed_helper=installed,
            )

            self.assertEqual(
                result,
                project
                / ".tools"
                / "Jarvis Accessibility Helper.app"
                / "Contents"
                / "MacOS"
                / "JarvisAccessibilityHelper",
            )


if __name__ == "__main__":
    unittest.main()
