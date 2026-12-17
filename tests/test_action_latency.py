"""Latency-stage and fast-lane routing regression tests."""

from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from action_contracts import (  # noqa: E402
    CommandLatencyTrace,
    ContractValidationError,
)
import main  # noqa: E402


class CommandLatencyTraceTests(unittest.TestCase):
    def test_metrics_use_monotonic_stage_boundaries(self):
        trace = CommandLatencyTrace(
            utterance_ended_at=10.0,
            final_asr_started_at=10.1,
            final_asr_completed_at=10.6,
            command_issued_at=10.65,
            plan_created_at=10.7,
            acknowledged_at=10.75,
            execution_started_at=10.8,
            verification_completed_at=11.2,
        )
        self.assertEqual(
            trace.metrics(),
            {
                "utterance_to_asr_start_ms": 100,
                "final_asr_ms": 500,
                "asr_to_plan_ms": 100,
                "plan_to_ack_ms": 50,
                "ack_to_execute_ms": 50,
                "execute_to_verify_ms": 400,
                "utterance_to_ack_ms": 750,
                "total_ms": 1_200,
            },
        )

    def test_out_of_order_or_nonfinite_boundaries_are_rejected(self):
        for overrides in (
            {"final_asr_started_at": 9.9},
            {"final_asr_completed_at": float("nan")},
            {"verification_completed_at": 10.5},
        ):
            values = {
                "utterance_ended_at": 10.0,
                "final_asr_started_at": 10.1,
                "final_asr_completed_at": 10.2,
                "command_issued_at": 10.3,
                "plan_created_at": 10.4,
                "acknowledged_at": 10.5,
                "execution_started_at": 10.6,
                "verification_completed_at": 10.8,
            }
            values.update(overrides)
            with self.subTest(overrides=overrides):
                with self.assertRaises(ContractValidationError):
                    CommandLatencyTrace(**values)


class FastLaneRoutingTests(unittest.TestCase):
    def test_fast_action_budgets_keep_human_approval_out_of_completion_slo(self):
        budget = main.VoiceAssistant._fast_action_completion_budget_ms
        self.assertEqual(
            budget("open:Google Chrome", requires_confirmation=False),
            3_000,
        )
        self.assertEqual(
            budget("browser:search", requires_confirmation=False),
            6_000,
        )
        self.assertEqual(
            budget("youtube:search", requires_confirmation=False),
            10_000,
        )
        self.assertEqual(
            budget("window:minimize", requires_confirmation=False),
            2_000,
        )
        self.assertIsNone(
            budget("quit:Safari", requires_confirmation=True)
        )

    def test_handled_fast_action_never_reaches_codex(self):
        assistant = main.VoiceAssistant.__new__(main.VoiceAssistant)
        assistant._handle_local_computer_action = mock.Mock(return_value=True)
        assistant._reply_lock = threading.RLock()
        assistant._turn_id = "turn-1"
        assistant._action_epoch = 0
        assistant._finish_voice_turn = mock.Mock()
        assistant.openclaw = mock.Mock()
        context = main.CommandAuthorizationContext(
            "task-1", "turn-1", "community"
        )
        from speech_output import SpeechSession
        with (
            mock.patch("tts.begin_speech_session", return_value=SpeechSession()),
            mock.patch("tts.finish_speech_session"),
        ):
            assistant._on_recognized("打开谷歌浏览器", context)
        assistant._handle_local_computer_action.assert_called_once_with(
            "打开谷歌浏览器", context
        )
        assistant.openclaw.send_and_wait_stream.assert_not_called()

    def test_snapshot_carries_trusted_latency_boundaries(self):
        assistant = SimpleNamespace(
            _action_lock=mock.MagicMock(),
            _action_admission_open=True,
            _action_epoch=5,
            _turn_id="turn-1",
            _speaker_verified=True,
            _verified_speaker_name="community",
        )
        context = main.VoiceAssistant._snapshot_command_authorization(
            assistant,
            utterance_ended_at=10.0,
            final_asr_started_at=10.1,
            final_asr_completed_at=10.6,
        )
        self.assertEqual(context.action_epoch, 5)
        self.assertEqual(context.utterance_ended_at, 10.0)
        self.assertEqual(context.final_asr_started_at, 10.1)
        self.assertEqual(context.final_asr_completed_at, 10.6)


if __name__ == "__main__":
    unittest.main()
