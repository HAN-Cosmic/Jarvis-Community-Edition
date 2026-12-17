"""Resolve the single macOS Accessibility helper identity used at runtime."""

from __future__ import annotations

from pathlib import Path


INSTALLED_ACCESSIBILITY_HELPER = Path(__file__).resolve().parents[1] / (
    ".tools/Jarvis Accessibility Helper.app/Contents/MacOS/"
    "JarvisAccessibilityHelper"
)


def resolve_accessibility_helper_path(
    *,
    project_root: Path,
    installed_helper: Path = INSTALLED_ACCESSIBILITY_HELPER,
) -> Path:
    """Prefer the exact app path authorized by macOS TCC.

    The project build remains a development fallback so the helper can still be
    built and tested before installation. Production runtime must not silently
    switch away from the installed, user-authorized application identity.
    """

    if installed_helper.is_file():
        return installed_helper
    return (
        project_root
        / ".tools"
        / "Jarvis Accessibility Helper.app"
        / "Contents"
        / "MacOS"
        / "JarvisAccessibilityHelper"
    )
