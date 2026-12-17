"""The brain is conversation-only and can never gain computer-operation tools."""

import sys
import threading
from pathlib import Path
from unittest import mock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from voice_brain import VoiceBrain, dialogue_config, get_voice_brain


@pytest.mark.parametrize(
    "text",
    ["今天的天气如何？", "打开网易云搜索王力宏", "网易云播放爱错", "Open NetEaseMusic and click play"],
)
def test_every_request_uses_the_tool_free_dialogue_client(text):
    dialogue = mock.Mock()
    VoiceBrain(dialogue).send_and_wait_stream(text, on_chunk=None)
    dialogue.send_and_wait_stream.assert_called_once_with(text, on_chunk=None)


def test_dialogue_config_strips_capabilities_requested_by_project_config():
    base = {
        "transport": "exec",
        "model": "unchanged-model",
        "proxy": "system",
        "mcp_allowlist": ["computer-use"],
        "computer_use_app_allowlist": ["com.netease.163music"],
        "timeout": 300,
        "reasoning_effort": "high",
    }
    config = dialogue_config(base)
    assert config["model"] == "unchanged-model"
    assert config["proxy"] == "system"
    assert config["transport"] == "app-server"
    assert config["mcp_allowlist"] == []
    assert config["computer_use_app_allowlist"] == []
    assert config["reasoning_effort"] == "low"
    assert config["timeout"] == 60
    assert base["mcp_allowlist"] == ["computer-use"]


@pytest.mark.parametrize("timeout", [None, 0, -5, "abc", float("inf"), float("nan"), 30])
def test_dialogue_timeout_is_always_bounded(timeout):
    value = dialogue_config({"timeout": timeout})["timeout"]
    assert 0 < value <= 60


def test_factory_builds_exactly_one_bridge_without_capabilities():
    project_config = {"mcp_allowlist": ["computer-use"], "model": "m"}
    with mock.patch("voice_brain._load_codex_config", return_value=project_config), \
            mock.patch("voice_brain.get_bridge") as factory:
        get_voice_brain(agent_id="jarvis", namespace="jarvis")
    factory.assert_called_once()
    kwargs = factory.call_args.kwargs
    assert kwargs["config"]["mcp_allowlist"] == []
    assert kwargs["config"]["computer_use_app_allowlist"] == []
    assert kwargs["namespace"] == "jarvis-dialogue-v1"


def test_cancel_reaches_active_request_and_concurrent_requests_are_rejected():
    dialogue = mock.Mock()
    brain = VoiceBrain(dialogue)
    entered, release = threading.Event(), threading.Event()

    def wait(*args, **kwargs):
        entered.set()
        release.wait(1)

    dialogue.send_and_wait_stream.side_effect = wait
    thread = threading.Thread(target=brain.send_and_wait_stream, args=("Hello",))
    thread.start()
    try:
        assert entered.wait(1)
        with pytest.raises(RuntimeError):
            brain.send_and_wait_stream("Another")
        brain.cancel_current_request()
        dialogue.cancel_current_request.assert_called_once()
    finally:
        release.set()
        thread.join(1)
    assert not thread.is_alive()
    brain.send_and_wait_stream("Next")


def test_idle_cancel_does_not_touch_the_client():
    dialogue = mock.Mock()
    assert VoiceBrain(dialogue).cancel_current_request() is False
    dialogue.cancel_current_request.assert_not_called()


def test_failed_request_releases_the_busy_flag():
    dialogue = mock.Mock()
    dialogue.send_and_wait_stream.side_effect = [RuntimeError("boom"), "ok"]
    brain = VoiceBrain(dialogue)
    with pytest.raises(RuntimeError):
        brain.send_and_wait_stream("first")
    assert brain.send_and_wait_stream("second") == "ok"


def test_lifecycle_reaches_the_client():
    dialogue = mock.Mock()
    brain = VoiceBrain(dialogue)
    brain.send_clear_command()
    brain.close()
    dialogue.send_clear_command.assert_called_once()
    dialogue.close.assert_called_once()
