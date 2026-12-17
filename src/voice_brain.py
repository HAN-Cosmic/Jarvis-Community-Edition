"""Conversation-only brain: Codex answers questions and never operates the computer.

Computer actions are limited to the fixed local command list in
``computer_actions``. Anything that list does not match is treated as
conversation, so the brain is always built without MCP servers or app access,
regardless of what the project config requests.
"""

from __future__ import annotations

import threading

from codex_bridge import CodexBridgeError, _load_codex_config, get_bridge

_DIALOGUE_TIMEOUT_SECONDS = 60.0


def dialogue_config(base: dict) -> dict:
    """Return ``base`` with every computer-operation capability removed."""
    config = dict(base)
    try:
        timeout = float(config.get("timeout") or _DIALOGUE_TIMEOUT_SECONDS)
    except (TypeError, ValueError):
        timeout = _DIALOGUE_TIMEOUT_SECONDS
    if not 0 < timeout <= _DIALOGUE_TIMEOUT_SECONDS:
        timeout = _DIALOGUE_TIMEOUT_SECONDS
    config.update(
        transport="app-server",
        mcp_allowlist=[],
        computer_use_app_allowlist=[],
        timeout=timeout,
        reasoning_effort="low",
    )
    return config


class VoiceBrain:
    """One active conversational request on a tool-free Codex client."""

    def __init__(self, dialogue_bridge):
        self._dialogue = dialogue_bridge
        self._lock = threading.Lock()
        self._busy = False

    def send_and_wait_stream(self, text: str, **callbacks):
        with self._lock:
            if self._busy:
                raise CodexBridgeError("Codex 正在处理上一条请求")
            self._busy = True
        try:
            return self._dialogue.send_and_wait_stream(text, **callbacks)
        finally:
            with self._lock:
                self._busy = False

    def cancel_current_request(self):
        with self._lock:
            busy = self._busy
        return bool(busy and self._dialogue.cancel_current_request())

    def send_stop_command(self):
        return self.cancel_current_request()

    def send_clear_command(self):
        self.cancel_current_request()
        self._dialogue.send_clear_command()
        return True

    def close(self):
        self.cancel_current_request()
        self._dialogue.close()

    def precheck_async(self):
        self._dialogue.precheck_async()

    def readiness_snapshot(self):
        return self._dialogue.readiness_snapshot()


def get_voice_brain(*, agent_id: str, namespace: str):
    from community_profile import runtime_profile
    provider = runtime_profile().provider
    if provider != "codex":
        from community_dialogue import TextDialogue
        return VoiceBrain(TextDialogue(provider))
    dialogue = get_bridge(
        agent_id=agent_id,
        namespace=f"{namespace}-dialogue-v1",
        config=dialogue_config(_load_codex_config()),
    )
    return VoiceBrain(dialogue)
