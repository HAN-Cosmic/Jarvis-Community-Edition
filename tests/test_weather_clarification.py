"""Missing location must not cause latency or fabricated weather data."""

import sys
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from local_responses import local_weather_clarification


def test_weather_without_city_is_answered_truthfully():
    assert local_weather_clarification("今天的天气如何？") == "Which city, sir? Live weather isn't connected yet."
    assert local_weather_clarification("今天的天气如何，请用中文回答。", chinese=True) == "您想查哪个城市？目前还没有连接实时天气服务。"


def test_weather_correction_never_overrides_location_or_compound_operations():
    for text in ("上海今天的天气如何？", "搜索今天的天气如何", "今天天气怎么样然后打开浏览器", "输入今天的天气如何", "不要告诉我今天的天气如何"):
        assert local_weather_clarification(text) is None


def test_missing_city_never_calls_cloud_or_computer_action():
    import main
    assistant = SimpleNamespace(events=mock.Mock(), visual=mock.Mock(),
                                _turn_id="authorized-turn", openclaw=mock.Mock(),
                                _handle_local_computer_action=mock.Mock())
    with mock.patch.object(main, "text_to_speech_play") as speak:
        main.VoiceAssistant._on_recognized_impl(assistant, "今天的天气如何？")
    reply = local_weather_clarification("今天的天气如何？")
    speak.assert_called_once_with(reply)
    assistant.visual.show_ai_text.assert_called_once_with(reply)
    assistant.openclaw.send_and_wait_stream.assert_not_called()
    assistant._handle_local_computer_action.assert_not_called()
