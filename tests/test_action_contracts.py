"""Adversarial tests for the verified-command and action-plan contracts."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from action_contracts import (  # noqa: E402
    ActionPlan,
    ContractValidationError,
    ExecutionResult,
    PlanLane,
    VerifiedCommand,
)
from action_kernel import (  # noqa: E402
    ActionKernel,
    RiskLevel,
    ToolCall,
    ToolDefinition,
    ToolResult,
)
from computer_actions import ComputerActionService  # noqa: E402


def verified_tool_result(message: str = "done") -> ToolResult:
    return ToolResult(
        True,
        True,
        message,
        observation={"state": "expected"},
        evidence=({"kind": "postcondition", "ok": True},),
    )


class ContractFixture(unittest.TestCase):
    def command(self, **overrides) -> VerifiedCommand:
        values = {
            "text": "打开谷歌浏览器",
            "task_id": "task-1",
            "turn_id": "turn-1",
            "principal_id": "community",
            "action_epoch": 7,
            "issued_at": 100.0,
        }
        values.update(overrides)
        return VerifiedCommand(**values)

    def plan(self, command=None, **overrides) -> ActionPlan:
        command = command or self.command()
        values = {
            "lane": PlanLane.FAST,
            "steps": (ToolCall("app.open", {"bundle_id": "com.google.Chrome"}),),
            "summary": "Open Google Chrome",
            "plan_id": "plan-capability-0001",
            "created_at": 100.1,
        }
        values.update(overrides)
        return ActionPlan.from_command(command, **values)


class VerifiedCommandTests(ContractFixture):
    def test_command_is_normalized_and_identity_bound(self):
        command = self.command(text="  打开谷歌浏览器  ")
        self.assertEqual(command.text, "打开谷歌浏览器")
        self.assertEqual(len(command.digest()), 64)
        changed = self.command(task_id="task-2")
        self.assertNotEqual(command.digest(), changed.digest())

    def test_empty_control_overlong_and_invalid_epoch_fail_closed(self):
        invalid_values = (
            {"text": ""},
            {"text": "open\x00Chrome"},
            {"text": "x" * 2_001},
            {"action_epoch": -1},
            {"action_epoch": True},
            {"principal_id": ""},
            {"issued_at": float("nan")},
        )
        for values in invalid_values:
            with self.subTest(values=values):
                with self.assertRaises(ContractValidationError):
                    self.command(**values)


class ActionPlanTests(ContractFixture):
    def test_plan_is_immutable_and_bound_to_exact_command(self):
        command = self.command()
        mutable_steps = [ToolCall("app.open", {"bundle_id": "com.google.Chrome"})]
        plan = self.plan(command, steps=mutable_steps)
        mutable_steps.append(ToolCall("shell.execute", {"command": "unsafe"}))
        self.assertEqual(len(plan.steps), 1)
        self.assertTrue(plan.is_bound_to(command))
        self.assertFalse(plan.is_bound_to(self.command(task_id="task-2")))

    def test_plan_rejects_missing_excessive_or_untyped_steps(self):
        invalid_steps = (
            (),
            tuple(ToolCall("app.open", {"bundle_id": str(index)}) for index in range(9)),
            ("app.open",),
        )
        for steps in invalid_steps:
            with self.subTest(step_count=len(steps)):
                with self.assertRaises(ContractValidationError):
                    self.plan(steps=steps)

    def test_plan_cannot_predate_verified_command(self):
        with self.assertRaises(ContractValidationError):
            self.plan(created_at=99.9)


class ExecutionResultTests(ContractFixture):
    def test_success_requires_complete_verified_evidence(self):
        plan = self.plan()
        report = ExecutionResult.from_tool_results(
            plan,
            (verified_tool_result(),),
            started_at=101.0,
            completed_at=101.2,
        )
        self.assertTrue(report.success)
        self.assertTrue(report.verified)
        self.assertEqual(report.duration_ms, 200)

        for result in (
            (),
            (ToolResult(True, True, "missing evidence"),),
            (ToolResult.rejected("failed", error="postcondition_failed"),),
        ):
            with self.subTest(result=result):
                rejected = ExecutionResult.from_tool_results(
                    plan,
                    result,
                    started_at=101.0,
                    completed_at=101.1,
                )
                self.assertFalse(rejected.success)
                self.assertFalse(rejected.verified)


class ServicePlanBindingTests(ContractFixture):
    def setUp(self):
        self.handler = mock.Mock(return_value=verified_tool_result())
        self.kernel = ActionKernel()
        self.kernel.register(
            ToolDefinition(
                "app.open",
                RiskLevel.REVERSIBLE,
                self.handler,
                lambda arguments: (
                    None
                    if set(arguments) == {"bundle_id"}
                    else "unexpected_arguments"
                ),
                "Open one app",
            )
        )
        self.service = ComputerActionService(
            system="Darwin", action_kernel=self.kernel
        )

    def test_plan_executes_only_with_matching_task_turn_and_principal(self):
        command = self.command()
        plan = self.plan(command)
        authorization = self.service.authorize_action(
            task_id=command.task_id,
            turn_id=command.turn_id,
            principal_id=command.principal_id,
        )
        report = self.service.execute_plan(
            plan, command=command, authorization=authorization
        )
        self.assertTrue(report.success)
        self.handler.assert_called_once()

    def test_cross_task_plan_is_rejected_before_handler(self):
        plan = self.plan(self.command(task_id="task-2"))
        authorization = self.service.authorize_action(
            task_id="task-1", turn_id="turn-1", principal_id="community"
        )
        report = self.service.execute_plan(
            plan,
            command=self.command(task_id="task-1"),
            authorization=authorization,
        )
        self.assertFalse(report.success)
        self.assertEqual(report.error, "plan_authorization_mismatch")
        self.handler.assert_not_called()

    def test_same_identity_plan_cannot_be_rebound_to_different_command(self):
        original = self.command(text="打开谷歌浏览器")
        substituted = self.command(text="关闭谷歌浏览器")
        plan = self.plan(original)
        authorization = self.service.authorize_action(
            task_id=original.task_id,
            turn_id=original.turn_id,
            principal_id=original.principal_id,
        )
        report = self.service.execute_plan(
            plan,
            command=substituted,
            authorization=authorization,
        )
        self.assertFalse(report.success)
        self.assertEqual(report.error, "plan_authorization_mismatch")
        self.handler.assert_not_called()

    def test_missing_authorization_fails_closed_without_handler(self):
        command = self.command()
        plan = self.plan(command)
        report = self.service.execute_plan(
            plan,
            command=command,
            authorization=None,
        )
        self.assertFalse(report.success)
        self.assertEqual(report.error, "plan_authorization_mismatch")
        self.handler.assert_not_called()


if __name__ == "__main__":
    unittest.main()
