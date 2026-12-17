"""A shorter end-of-speech wait applies only to commands that cannot grow."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import main  # noqa: E402
from asr_endpoint import (  # noqa: E402
    FAST_COMMAND_SILENCE_SECONDS,
    MODEL_RULE2_SILENCE_SECONDS,
    is_closed_command,
    should_finalize_utterance,
)
from computer_actions import ComputerActionService  # noqa: E402


@pytest.fixture(scope="module")
def service():
    return ComputerActionService(system="Darwin")


def finalize(**overrides):
    values = dict(
        model_endpoint=False,
        recognition_result="暂停播放",
        silence_duration=FAST_COMMAND_SILENCE_SECONDS,
        closed_command=True,
        vad_available=True,
    )
    values.update(overrides)
    return should_finalize_utterance(**values)


# ── endpoint policy ──────────────────────────────────────────────────────


def test_closed_command_finalizes_at_the_short_threshold():
    assert FAST_COMMAND_SILENCE_SECONDS < MODEL_RULE2_SILENCE_SECONDS
    assert finalize()
    assert not finalize(silence_duration=FAST_COMMAND_SILENCE_SECONDS - 0.01)


@pytest.mark.parametrize(
    "overrides",
    [
        {"closed_command": False},
        {"vad_available": False},
        {"recognition_result": ""},
        {"recognition_result": "   "},
    ],
)
def test_short_threshold_needs_closed_command_vad_and_text(overrides):
    assert not finalize(**overrides)


def test_default_arguments_keep_the_conversational_thresholds():
    assert not should_finalize_utterance(
        model_endpoint=True,
        recognition_result="暂停播放",
        silence_duration=MODEL_RULE2_SILENCE_SECONDS - 0.01,
    )


def test_closed_command_never_delays_the_standard_endpoint():
    assert finalize(model_endpoint=True, silence_duration=MODEL_RULE2_SILENCE_SECONDS,
                    closed_command=False)


# ── which commands are closed ────────────────────────────────────────────


@pytest.mark.parametrize(
    "text",
    ["打开网易云音乐", "打开谷歌浏览器", "暂停播放", "调低音量", "静音",
     "最小化谷歌浏览器", "打开备忘录", "打开知乎"],
)
def test_commands_without_a_free_text_slot_are_closed(service, text):
    assert is_closed_command(service.peek_action_id(text))


@pytest.mark.parametrize(
    "text",
    [
        # Open-ended: the speaker may still be adding to the query or title.
        "搜索苹果",
        "在谷歌搜索苹果",
        "在网易云音乐搜索王力宏的爱错",
        "在网易云音乐播放王力宏的爱错",
        "在 YouTube 搜索 OpenAI",
        # Prefix of "播放 <歌手> 的 <歌名>".
        "播放",
        "继续播放",
        # Needs physical confirmation; no reason to rush it.
        "退出谷歌浏览器",
        # Not commands at all.
        "今天天气怎么样",
        "介绍一下你自己",
        "打开一个不存在的应用",
        "",
    ],
)
def test_open_ended_confirmed_and_unknown_speech_is_not_closed(service, text):
    assert not is_closed_command(service.peek_action_id(text))


@pytest.mark.parametrize("value", [None, 1, b"open:x", ["open:x"], "", "openx", "ui:text:staged"])
def test_malformed_action_ids_are_not_closed(value):
    assert not is_closed_command(value)


# ── peeking must not act or stage anything ───────────────────────────────


@pytest.mark.parametrize(
    "text",
    ["输入你好世界", "请帮我写入明天开会", "在备忘录里输入测试", "type hello into notes",
     "打开网易云音乐", "x" * 200],
)
def test_peek_has_no_side_effects(service, text):
    service._pending_text = "earlier dictation"
    with mock.patch.object(service, "execute") as execute, \
            mock.patch.object(service, "execute_plan") as execute_plan:
        service.peek_action_id(text)
    assert service._pending_text == "earlier dictation"
    execute.assert_not_called()
    execute_plan.assert_not_called()
    service._pending_text = None


def test_dictation_is_never_classified_from_partial_speech(service):
    assert service.peek_action_id("输入你好世界") is None
    assert service.peek_action_id("在备忘录里输入打开网易云音乐") is None


# ── runtime wiring ───────────────────────────────────────────────────────


def assistant(peek, **cfg):
    return SimpleNamespace(
        current_cfg=cfg,
        computer_actions=SimpleNamespace(peek_action_id=peek),
    )


def closed(target, text="暂停播放", silence=FAST_COMMAND_SILENCE_SECONDS):
    return main.VoiceAssistant._is_closed_command_text(target, text, silence)


def test_runtime_check_is_lazy_and_cached_per_caption():
    peek = mock.Mock(return_value="media:pause")
    target = assistant(peek)
    assert not closed(target, silence=FAST_COMMAND_SILENCE_SECONDS - 0.1)
    peek.assert_not_called()
    assert closed(target)
    assert closed(target)
    peek.assert_called_once()
    peek.return_value = "browser:search"
    assert not closed(target, text="搜索苹果")
    assert peek.call_count == 2


def test_runtime_check_can_be_switched_off_in_config():
    peek = mock.Mock(return_value="media:pause")
    assert not closed(assistant(peek, fast_command_endpoint=False))
    peek.assert_not_called()


@pytest.mark.parametrize("text", ["", "   ", None])
def test_runtime_check_ignores_empty_captions(text):
    peek = mock.Mock(return_value="media:pause")
    assert not closed(assistant(peek), text=text)
    peek.assert_not_called()


def test_runtime_check_failure_falls_back_to_standard_timing():
    target = assistant(mock.Mock(side_effect=RuntimeError("router broke")))
    assert not closed(target)


# ── phrasings added to the fixed list (2026-11-12) ───────────────────────


@pytest.mark.parametrize("text", ["在谷歌搜索OpenAI。", "用谷歌搜一下今天的新闻", "谷歌搜索苹果", "google搜索苹果"])
def test_google_alias_routes_to_browser_search(service, text):
    proposal = service.propose(text)
    assert proposal is not None and proposal.action_id == "browser:search"


@pytest.mark.parametrize("text", ["谷歌是什么", "谷歌", "在谷歌", "谷歌搜索", "搜索", "搜一下", "搜索。"])
def test_google_alias_without_a_query_is_not_a_search(service, text):
    proposal = service.propose(text)
    assert proposal is None or proposal.action_id != "browser:search"
