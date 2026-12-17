"""Missing or stale observations must not manufacture performance evidence."""

from types import SimpleNamespace
from unittest import mock
from pathlib import Path
import sys

import numpy as np
import pytest

from src.utterance_capture import SpeechGatedAudioBuffer
from src.voice_latency import estimated_voice_latency
sys.path.insert(0, str(Path(__file__).parents[1] / "src"))
import main


def test_waiting_silence_does_not_move_last_voice_and_clear_rotates_id():
    buffer = SpeechGatedAudioBuffer(100)
    initial = buffer.capture_id
    buffer.feed(np.ones(10), speech_detected=True, observed_at=10.0)
    buffer.feed(np.zeros(10), speech_detected=False, observed_at=11.0)
    assert buffer.last_vad_positive_at == 10.0
    buffer.clear()
    assert buffer.capture_id != initial
    assert buffer.last_vad_positive_at is None
    buffer.feed(np.zeros(10), speech_detected=False, observed_at=12.0)
    assert buffer.last_vad_positive_at is None


@pytest.mark.parametrize("timestamp,vad", [(None, True), (float("nan"), True),
                                            (9.0, True), (11.0, False)])
def test_untrusted_clock_or_vad_invalidates_entire_capture(timestamp, vad):
    buffer = SpeechGatedAudioBuffer(100)
    buffer.feed(np.ones(10), speech_detected=True, observed_at=10.0)
    buffer.feed(np.ones(10), speech_detected=True, observed_at=timestamp, vad_available=vad)
    buffer.feed(np.ones(10), speech_detected=True, observed_at=12.0)
    assert buffer.last_vad_positive_at is None
    assert buffer.sample_count > 0


def test_forced_audio_has_no_fabricated_voice_timestamp():
    buffer = SpeechGatedAudioBuffer(100)
    buffer.feed(np.ones(10), speech_detected=True, observed_at=10.0)
    buffer.append(np.ones(10))
    assert buffer.last_vad_positive_at is None


def test_wait_and_dispatch_are_measured_separately():
    metrics = estimated_voice_latency(10, 11.5, 11.6, 12.5)
    assert metrics["endpoint_wait_estimate_ms"] == 1500
    assert metrics["endpoint_to_speaker_completed_ms"] == 100
    assert metrics["speech_to_execution_estimate_ms"] == 2500


@pytest.mark.parametrize("values", [(None, 11, 12), (10, 9, 12),
                                   (10, 11, float("inf")), (True, 11, 12),
                                   (10, 11, 12, 11.5)])
def test_invalid_estimates_are_unknown(values):
    assert estimated_voice_latency(*values)["timing_available"] is False


def test_empty_command_speaker_rejection_keeps_capture_and_turn_identity():
    assistant = SimpleNamespace(_speaker_enabled=True, _speaker_extractor=object(),
                                _speaker_manager=object(), _turn_id="turn-test",
                                events=mock.Mock(),
                                _refresh_speaker_verification=lambda: "ready")
    result = main.VoiceAssistant._verify_speaker_on_wake(
        assistant, [], stage="command", capture_id="capture-test"
    )
    assert result is False
    args = assistant.events.log.call_args
    assert args.args[0] == "speaker.rejected"
    assert args.kwargs["turn_id"] == "turn-test"
    assert args.kwargs["capture_id"] == "capture-test"


def test_context_preserves_capture_after_buffer_reset():
    assistant = SimpleNamespace(_action_lock=mock.MagicMock(), _action_admission_open=True,
                                _action_epoch=3, _turn_id="turn-test", _speaker_verified=True,
                                _verified_speaker_name="test")
    buffer = SpeechGatedAudioBuffer(100)
    buffer.feed(np.ones(10), speech_detected=True, observed_at=10.0)
    context = main.VoiceAssistant._snapshot_command_authorization(
        assistant, capture_id=buffer.capture_id, last_vad_positive_at=buffer.last_vad_positive_at,
        utterance_ended_at=11.0, speaker_completed_at=11.1,
    )
    capture_id = buffer.capture_id
    buffer.clear()
    assert context.capture_id == capture_id
    assert context.last_vad_positive_at == 10.0


def test_runtime_emits_correlated_estimate_even_without_legacy_trace():
    context = main.CommandAuthorizationContext(
        "task-test", "turn-test", "test", utterance_ended_at=11.5,
        capture_id="capture-test", last_vad_positive_at=10.0,
        speaker_completed_at=11.6,
    )
    assistant = SimpleNamespace(
        computer_actions=SimpleNamespace(last_plan_result=SimpleNamespace(started_at=12.5)),
        events=mock.Mock(),
    )
    main.VoiceAssistant._log_fast_action_latency(
        assistant, context=context, command=None,
        plan=SimpleNamespace(plan_id="plan-test"), acknowledged_at=None,
        action_id="open:test", requires_confirmation=False,
    )
    call = assistant.events.log.call_args_list[0]
    assert call.args == ("voice.action.latency",)
    assert call.kwargs["capture_id"] == "capture-test"
    assert call.kwargs["speech_to_execution_estimate_ms"] == 2500


def test_wake_rejection_is_not_attached_to_previous_turn():
    assistant = SimpleNamespace(_speaker_enabled=True, _speaker_extractor=object(),
                                _speaker_manager=object(), _turn_id="previous-turn",
                                events=mock.Mock(),
                                _refresh_speaker_verification=lambda: "ready")
    main.VoiceAssistant._verify_speaker_on_wake(assistant, [], stage="wake")
    assert assistant.events.log.call_args.kwargs["turn_id"] is None


def test_timing_does_not_count_missing_playback_or_stale_voice():
    from src.voice_latency import reply_timing
    assert reply_timing(10, 11, 11.5) == {"vad_to_device_estimate_ms": 1500,
                                        "dispatch_to_device_ms": 500}
    for start, dispatched, played in [(10, 11, None), (10, 11, 9),
                                      (10, 11, float("nan")), (10, 11, True)]:
        assert reply_timing(start, dispatched, played) == {}
    assert reply_timing(None, 11, 13) == {"dispatch_to_device_ms": 2000}
    assert reply_timing(12, 11, 13) == {"dispatch_to_device_ms": 2000}


def test_recent_reply_window_includes_failures_and_spans_days(tmp_path):
    import json
    from scripts.check_reply_latency import recent_attempts

    def event(i):
        return json.dumps({"event": "reply.timing", "route": "local",
                           "vad_to_device_estimate_ms": i}) + "\n"

    (tmp_path / "events_20261213.jsonl").write_text("".join(map(event, range(25))))
    (tmp_path / "events_20261214.jsonl").write_text(
        event(25) + '{"event":"reply.timing","route":"cloud"}\n' +
        '{"event":"wake.keyword"}\n{"event":"reply.timing"')
    rows = list(recent_attempts(tmp_path))
    assert len(rows) == 20
    assert rows[:2] == [("cloud", None), ("local", 25)]
    assert rows[-1] == ("local", 7)
