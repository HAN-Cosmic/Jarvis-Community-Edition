"""Adversarial tests for the capability-gated local action kernel."""

from __future__ import annotations

import json
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from action_kernel import (  # noqa: E402
    ActionAuthorization,
    ActionKernel,
    ConfirmationGrant,
    RiskLevel,
    ToolCall,
    ToolDefinition,
    ToolResult,
)


class FakeClock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class TokenFactory:
    def __init__(self) -> None:
        self.value = 0

    def __call__(self) -> str:
        self.value += 1
        return f"kernel-capability-{self.value:04d}"


def exact_arguments(*expected_names):
    expected = set(expected_names)

    def validate(arguments):
        return None if set(arguments) == expected else "unexpected_arguments"

    return validate


def verified_result(message="verified"):
    return ToolResult(
        True,
        True,
        message,
        observation={"state": "expected"},
        evidence=({"kind": "postcondition", "ok": True},),
    )


class KernelFixture(unittest.TestCase):
    def setUp(self):
        self.clock = FakeClock()
        self.tokens = TokenFactory()
        self.handler = mock.Mock(return_value=verified_result())
        self.kernel = ActionKernel(clock=self.clock, token_issuer=self.tokens)
        self.kernel.register(
            ToolDefinition(
                "app.quit",
                RiskLevel.CONFIRMATION_REQUIRED,
                self.handler,
                exact_arguments("bundle_id"),
                "Quit one exact application",
            )
        )
        self.call = ToolCall("app.quit", {"bundle_id": "com.google.Chrome"})

    def authorize(self, **overrides):
        values = {
            "task_id": "task-1",
            "turn_id": "turn-1",
            "principal_id": "community",
            "ttl_seconds": 30.0,
        }
        values.update(overrides)
        return self.kernel.issue_action_authorization(**values)


class ToolCallBoundaryTests(unittest.TestCase):
    def test_unknown_tool_is_denied_without_handler(self):
        kernel = ActionKernel()
        call = ToolCall("shell.execute", {"command": "rm -rf x"})
        result = kernel.execute(call, authorization=None)
        self.assertFalse(result.success)
        self.assertEqual(result.error, "unknown_tool")

    def test_registered_tool_rejects_extra_arguments(self):
        handler = mock.Mock(return_value=verified_result())
        kernel = ActionKernel()
        kernel.register(
            ToolDefinition(
                "youtube.search",
                RiskLevel.REVERSIBLE,
                handler,
                exact_arguments("query"),
                "Search YouTube",
            )
        )
        for extra in ("url", "selector", "approved", "speaker_verified", "risk"):
            with self.subTest(extra=extra):
                call = ToolCall("youtube.search", {"query": "OpenAI", extra: True})
                result = kernel.execute(call, authorization=None)
                self.assertEqual(result.error, "unexpected_arguments")
        handler.assert_not_called()

    def test_raw_json_rejects_duplicate_keys_nan_and_extra_envelope_fields(self):
        payloads = (
            '{"name":"youtube.search","name":"shell.execute","arguments":{}}',
            '{"name":"youtube.search","arguments":{"score":NaN}}',
            '{"name":"youtube.search","arguments":{},"approved":true}',
        )
        for payload in payloads:
            with self.subTest(payload=payload):
                with self.assertRaises(ValueError):
                    ToolCall.from_json(payload)

    def test_direct_arguments_reject_non_finite_and_non_json_values(self):
        for value in (float("nan"), float("inf"), {"set"}, b"bytes", object()):
            with self.subTest(value=type(value).__name__):
                with self.assertRaises(ValueError):
                    ToolCall("youtube.search", {"query": value})

    def test_arguments_are_deeply_copied_and_immutable(self):
        source = {"query": "OpenAI", "filters": {"channels": ["official"]}}
        call = ToolCall("youtube.search", source)
        digest = call.digest()
        source["query"] = "changed"
        source["filters"]["channels"].append("malicious")
        self.assertEqual(call.arguments["query"], "OpenAI")
        self.assertEqual(tuple(call.arguments["filters"]["channels"]), ("official",))
        with self.assertRaises(TypeError):
            call.arguments["query"] = "mutated"
        with self.assertRaises(AttributeError):
            call.arguments["filters"]["channels"].append("mutated")
        self.assertEqual(call.digest(), digest)


class AuthorizationBindingTests(KernelFixture):
    def test_all_tools_require_action_authorization(self):
        result = self.kernel.execute(self.call, authorization=None)
        self.assertEqual(result.error, "authorization_required")
        self.handler.assert_not_called()

    def test_forged_authorization_is_rejected(self):
        forged = ActionAuthorization(
            "forged-capability-token",
            "task-1",
            "turn-1",
            "community",
            self.clock() + 30,
        )
        result = self.kernel.execute(self.call, authorization=forged)
        self.assertEqual(result.error, "authorization_required")
        self.handler.assert_not_called()

    def test_authorization_is_bound_to_task_turn_principal_and_expiry(self):
        authorization = self.authorize()
        variants = (
            ActionAuthorization(
                authorization.token,
                "task-2",
                authorization.turn_id,
                authorization.principal_id,
                authorization.expires_at,
            ),
            ActionAuthorization(
                authorization.token,
                authorization.task_id,
                "turn-2",
                authorization.principal_id,
                authorization.expires_at,
            ),
            ActionAuthorization(
                authorization.token,
                authorization.task_id,
                authorization.turn_id,
                "mallory",
                authorization.expires_at,
            ),
        )
        for variant in variants:
            with self.subTest(variant=variant):
                result = self.kernel.execute(self.call, authorization=variant)
                self.assertEqual(result.error, "authorization_required")
        self.clock.advance(31)
        expired = self.kernel.execute(self.call, authorization=authorization)
        self.assertEqual(expired.error, "authorization_required")
        self.handler.assert_not_called()

    def test_confirmation_is_bound_to_authorization_and_exact_call(self):
        authorization = self.authorize()
        confirmation = self.kernel.issue_confirmation_grant(
            self.call, authorization=authorization
        )
        other = ToolCall("app.quit", {"bundle_id": "com.apple.TextEdit"})
        result = self.kernel.execute(
            other,
            authorization=authorization,
            confirmation=confirmation,
        )
        self.assertEqual(result.error, "confirmation_required")
        self.handler.assert_not_called()

    def test_confirmation_is_single_use(self):
        authorization = self.authorize()
        confirmation = self.kernel.issue_confirmation_grant(
            self.call, authorization=authorization
        )
        first = self.kernel.execute(
            self.call,
            authorization=authorization,
            confirmation=confirmation,
        )
        second = self.kernel.execute(
            self.call,
            authorization=authorization,
            confirmation=confirmation,
        )
        self.assertTrue(first.success)
        self.assertEqual(second.error, "confirmation_required")
        self.assertEqual(self.handler.call_count, 1)

    def test_confirmation_concurrent_consumption_executes_once(self):
        authorization = self.authorize()
        confirmation = self.kernel.issue_confirmation_grant(
            self.call, authorization=authorization
        )
        barrier = threading.Barrier(3)
        results = []

        def run():
            barrier.wait()
            results.append(
                self.kernel.execute(
                    self.call,
                    authorization=authorization,
                    confirmation=confirmation,
                )
            )

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        barrier.wait()
        for thread in threads:
            thread.join()
        self.assertEqual(sum(result.success for result in results), 1)
        self.assertEqual(self.handler.call_count, 1)

    def test_invalidation_revokes_confirmation_and_authorization(self):
        authorization = self.authorize()
        confirmation = self.kernel.issue_confirmation_grant(
            self.call, authorization=authorization
        )
        self.kernel.invalidate_authorizations(turn_id="turn-1")
        result = self.kernel.execute(
            self.call,
            authorization=authorization,
            confirmation=confirmation,
        )
        self.assertEqual(result.error, "authorization_required")
        self.handler.assert_not_called()


class PlanPreflightTests(unittest.TestCase):
    def setUp(self):
        self.handler = mock.Mock(return_value=verified_result())
        self.kernel = ActionKernel(token_issuer=TokenFactory())
        self.kernel.register(
            ToolDefinition(
                "youtube.search",
                RiskLevel.REVERSIBLE,
                self.handler,
                exact_arguments("query"),
                "Search YouTube",
            )
        )
        self.authorization = self.kernel.issue_action_authorization(
            task_id="task-1", turn_id="turn-1", principal_id="community"
        )

    def test_unknown_later_step_prevents_every_handler_call(self):
        calls = (
            ToolCall("youtube.search", {"query": "OpenAI"}),
            ToolCall("shell.execute", {"command": "rm -rf x"}),
        )
        result = self.kernel.execute_plan(calls, authorization=self.authorization)
        self.assertEqual(result[0].error, "unknown_tool")
        self.handler.assert_not_called()

    def test_invalid_later_arguments_prevent_every_handler_call(self):
        calls = (
            ToolCall("youtube.search", {"query": "OpenAI"}),
            ToolCall("youtube.search", {"query": "safe", "url": "https://evil.test"}),
        )
        result = self.kernel.execute_plan(calls, authorization=self.authorization)
        self.assertEqual(result[0].error, "unexpected_arguments")
        self.handler.assert_not_called()

    def test_missing_later_confirmation_prevents_safe_prefix(self):
        confirmed = mock.Mock(return_value=verified_result())
        self.kernel.register(
            ToolDefinition(
                "app.quit",
                RiskLevel.CONFIRMATION_REQUIRED,
                confirmed,
                exact_arguments("bundle_id"),
                "Quit app",
            )
        )
        calls = (
            ToolCall("youtube.search", {"query": "OpenAI"}),
            ToolCall("app.quit", {"bundle_id": "com.google.Chrome"}),
        )
        result = self.kernel.execute_plan(calls, authorization=self.authorization)
        self.assertEqual(result[0].error, "confirmation_required")
        self.handler.assert_not_called()
        confirmed.assert_not_called()

    def test_runtime_failure_stops_later_steps(self):
        self.handler.side_effect = [
            ToolResult.rejected("failed", error="postcondition_failed"),
            verified_result(),
        ]
        calls = (
            ToolCall("youtube.search", {"query": "one"}),
            ToolCall("youtube.search", {"query": "two"}),
        )
        results = self.kernel.execute_plan(calls, authorization=self.authorization)
        self.assertEqual(len(results), 1)
        self.assertEqual(self.handler.call_count, 1)

    def test_preconsumed_confirmation_must_still_be_live_at_its_step(self):
        clock = FakeClock()
        safe_handler = mock.Mock()

        def advance_clock(_arguments, _context, _event):
            clock.advance(1.0)
            return verified_result()

        safe_handler.side_effect = advance_clock
        confirmed_handler = mock.Mock(return_value=verified_result())
        kernel = ActionKernel(clock=clock, token_issuer=TokenFactory())
        kernel.register(
            ToolDefinition(
                "youtube.search",
                RiskLevel.REVERSIBLE,
                safe_handler,
                exact_arguments("query"),
                "Search YouTube",
            )
        )
        kernel.register(
            ToolDefinition(
                "app.quit",
                RiskLevel.CONFIRMATION_REQUIRED,
                confirmed_handler,
                exact_arguments("bundle_id"),
                "Quit app",
            )
        )
        authorization = kernel.issue_action_authorization(
            task_id="task-1", turn_id="turn-1", principal_id="community"
        )
        confirmed_call = ToolCall(
            "app.quit", {"bundle_id": "com.google.Chrome"}
        )
        confirmation = kernel.issue_confirmation_grant(
            confirmed_call,
            authorization=authorization,
            ttl_seconds=0.1,
        )

        results = kernel.execute_plan(
            (
                ToolCall("youtube.search", {"query": "OpenAI"}),
                confirmed_call,
            ),
            authorization=authorization,
            confirmations={1: confirmation},
        )

        self.assertTrue(results[0].success)
        self.assertEqual(results[1].error, "confirmation_required")
        confirmed_handler.assert_not_called()

    def test_plan_sequence_is_frozen_before_preview_and_confirmation(self):
        confirmed_handler = mock.Mock(return_value=verified_result())
        self.kernel.register(
            ToolDefinition(
                "app.quit",
                RiskLevel.CONFIRMATION_REQUIRED,
                confirmed_handler,
                exact_arguments("bundle_id"),
                "Quit app",
            )
        )
        approved_call = ToolCall(
            "app.quit", {"bundle_id": "com.apple.TextEdit"}
        )
        substituted_call = ToolCall(
            "app.quit", {"bundle_id": "com.google.Chrome"}
        )

        class ChangingSequence:
            def __init__(self):
                self.iterations = 0

            def __iter__(self):
                self.iterations += 1
                return iter(
                    (approved_call,)
                    if self.iterations < 3
                    else (substituted_call,)
                )

            def __len__(self):
                return 1

        calls = ChangingSequence()
        confirmation = self.kernel.issue_confirmation_grant(
            approved_call,
            authorization=self.authorization,
        )

        results = self.kernel.execute_plan(
            calls,
            authorization=self.authorization,
            confirmations={0: confirmation},
        )

        self.assertTrue(results[0].success)
        self.assertEqual(calls.iterations, 1)
        called_arguments = confirmed_handler.call_args.args[0]
        self.assertEqual(called_arguments["bundle_id"], "com.apple.TextEdit")


class ResultAndCancellationTests(unittest.TestCase):
    def make_kernel(self, handler, validator=None, clock=None):
        kernel = ActionKernel(clock=clock or FakeClock(), token_issuer=TokenFactory())
        kernel.register(
            ToolDefinition(
                "youtube.search",
                RiskLevel.REVERSIBLE,
                handler,
                validator or exact_arguments("query"),
                "Search YouTube",
            )
        )
        authorization = kernel.issue_action_authorization(
            task_id="task-1", turn_id="turn-1", principal_id="community"
        )
        return kernel, authorization

    def test_handler_exception_and_malformed_result_fail_closed(self):
        for handler in (mock.Mock(side_effect=RuntimeError("boom")), mock.Mock(return_value=None)):
            with self.subTest(handler=handler):
                kernel, auth = self.make_kernel(handler)
                result = kernel.execute(
                    ToolCall("youtube.search", {"query": "OpenAI"}),
                    authorization=auth,
                )
                self.assertFalse(result.success)
                self.assertIn(result.error, {"executor_error", "invalid_executor_result"})

    def test_success_requires_verified_nonempty_evidence(self):
        for invalid in (
            ToolResult(True, False, "not verified", evidence=({"ok": True},)),
            ToolResult(True, True, "no evidence", evidence=()),
        ):
            with self.subTest(invalid=invalid):
                kernel, auth = self.make_kernel(mock.Mock(return_value=invalid))
                result = kernel.execute(
                    ToolCall("youtube.search", {"query": "OpenAI"}),
                    authorization=auth,
                )
                self.assertEqual(result.error, "verification_missing")

    def test_cancel_set_by_handler_cannot_commit_late_success(self):
        cancel = threading.Event()

        def handler(_arguments, _context, event):
            event.set()
            return verified_result()

        kernel, auth = self.make_kernel(handler)
        result = kernel.execute(
            ToolCall("youtube.search", {"query": "OpenAI"}),
            authorization=auth,
            cancel_event=cancel,
        )
        self.assertEqual(result.error, "cancelled_after_dispatch")

    def test_authorization_expiring_during_handler_cannot_commit_success(self):
        clock = FakeClock()

        def handler(_arguments, _context, _event):
            clock.advance(31)
            return verified_result()

        kernel, auth = self.make_kernel(handler, clock=clock)
        result = kernel.execute(
            ToolCall("youtube.search", {"query": "OpenAI"}),
            authorization=auth,
        )
        self.assertEqual(result.error, "authorization_expired_after_dispatch")

    def test_policy_is_rechecked_immediately_before_side_effect(self):
        validator = mock.Mock(side_effect=[None, "policy_changed"])
        handler = mock.Mock(return_value=verified_result())
        kernel, auth = self.make_kernel(handler, validator=validator)
        result = kernel.execute(
            ToolCall("youtube.search", {"query": "OpenAI"}),
            authorization=auth,
        )
        self.assertEqual(result.error, "precondition_changed")
        handler.assert_not_called()


if __name__ == "__main__":
    unittest.main()
