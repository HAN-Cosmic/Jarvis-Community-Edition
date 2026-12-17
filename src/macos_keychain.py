"""Minimal macOS Keychain access for runtime secrets.

Secrets are never read from project files or environment variables. Storage is
delegated to the native ``security`` prompt, so the secret does not pass through
Python, shell history, environment variables, or process arguments.
"""

from __future__ import annotations

import getpass
import subprocess
from dataclasses import dataclass
from typing import Callable, Sequence


class KeychainError(RuntimeError):
    """Raised when a Keychain operation cannot be completed safely."""


Runner = Callable[..., subprocess.CompletedProcess[str]]


@dataclass(frozen=True)
class KeychainSecret:
    service: str
    account: str
    security_path: str = "/usr/bin/security"

    def _base_args(self) -> list[str]:
        return ["-s", self.service, "-a", self.account]

    def exists(self, *, runner: Runner = subprocess.run) -> bool:
        completed = runner(
            [self.security_path, "find-generic-password", *self._base_args()],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if completed.returncode == 0:
            return True
        if completed.returncode == 44:
            return False
        raise KeychainError("macOS Keychain status check failed")

    def read(self, *, runner: Runner = subprocess.run) -> str:
        completed = runner(
            [
                self.security_path,
                "find-generic-password",
                *self._base_args(),
                "-w",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if completed.returncode != 0:
            raise KeychainError("Doubao API Key is unavailable in macOS Keychain")
        secret = completed.stdout.rstrip("\r\n")
        if not secret:
            raise KeychainError("Doubao API Key in macOS Keychain is empty")
        return secret

    def store_interactive(self, *, runner: Runner = subprocess.run) -> None:
        completed = runner(
            [
                self.security_path,
                "add-generic-password",
                "-U",
                *self._base_args(),
                "-w",
            ],
            timeout=120,
            check=False,
        )
        if completed.returncode != 0:
            raise KeychainError("macOS Keychain refused to store the API Key")


def default_doubao_keychain() -> KeychainSecret:
    return KeychainSecret(
        service="com.community.jarvis.doubao-asr",
        account=getpass.getuser(),
    )
