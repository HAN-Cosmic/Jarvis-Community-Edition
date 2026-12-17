import subprocess

import pytest

from src.macos_keychain import KeychainError, KeychainSecret


def test_keychain_read_returns_secret_without_logging_or_shell():
    calls = []

    def runner(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, stdout="secret-value\n", stderr="")

    ref = KeychainSecret("test.service", "tester")
    assert ref.read(runner=runner) == "secret-value"
    assert calls[0][0] == [
        "/usr/bin/security",
        "find-generic-password",
        "-s",
        "test.service",
        "-a",
        "tester",
        "-w",
    ]
    assert calls[0][1]["capture_output"] is True


def test_keychain_missing_secret_fails_closed():
    def runner(args, **kwargs):
        return subprocess.CompletedProcess(args, 44, stdout="", stderr="not found")

    with pytest.raises(KeychainError, match="unavailable"):
        KeychainSecret("test.service", "tester").read(runner=runner)


def test_keychain_store_uses_native_prompt_without_secret_in_argv():
    calls = []

    def runner(args, **kwargs):
        calls.append((args, kwargs))
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    KeychainSecret("test.service", "tester").store_interactive(runner=runner)
    assert calls[0][0] == [
        "/usr/bin/security",
        "add-generic-password",
        "-U",
        "-s",
        "test.service",
        "-a",
        "tester",
        "-w",
    ]
    assert calls[0][1]["check"] is False
