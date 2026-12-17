"""Local preferences are independent of enrollment and cloud credentials."""
from dataclasses import dataclass
from functools import cache
import getpass
import json
from pathlib import Path
import re

from macos_keychain import KeychainSecret

ROOT = Path(__file__).resolve().parents[1]
PROFILE = ROOT / "data/community.json"
LABELS = {"codex": "Codex", "claude": "Claude", "deepseek": "DeepSeek"}


@dataclass(frozen=True)
class Profile:
    provider: str = "codex"
    name: str = "sir"
    voice: str = "system"

    def __post_init__(self):
        if (not isinstance(self.provider, str) or self.provider not in LABELS
                or not isinstance(self.name, str) or not 1 <= len(self.name) <= 24
                or not self.name[0].isalpha() or self.name.strip() != self.name
                or not all(c.isalpha() or c in " -'·" for c in self.name)
                or not isinstance(self.voice, str)
                or not re.fullmatch(r"system|[0-9a-f]{32}", self.voice)):
            raise ValueError("Invalid local preferences")

    def voice_path(self):
        if self.voice == "system":
            return None
        path = ROOT / "models/piper" / self.voice / "voice.onnx"
        for item in (path, path.with_suffix(".onnx.json")):
            if item.resolve() != item or not item.is_file() or not item.stat().st_size:
                raise ValueError("Missing or unsafe voice files")
        return str(path)

    def address(self, line):
        return re.sub(r"\bsir\b", self.name, line, flags=re.I)


def load_profile():
    if PROFILE.resolve() != PROFILE:
        raise ValueError("Invalid preferences path")
    if not PROFILE.exists():
        return Profile()
    if not PROFILE.is_file() or PROFILE.stat().st_size > 2048:
        raise ValueError("Invalid preferences file")
    data = json.loads(PROFILE.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or set(data) != {"provider", "name", "voice"}:
        raise ValueError("Invalid preferences schema")
    return Profile(**data)


def credential(provider):
    if provider not in ("claude", "deepseek"):
        raise ValueError("No API credential for this provider")
    return KeychainSecret("org.community.jarvis." + provider, getpass.getuser())


@cache
def runtime_profile():
    profile = load_profile()
    if profile.voice_path():
        from piper import PiperVoice
    return profile
