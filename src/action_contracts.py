"""Immutable contracts between verified voice input and capability execution."""

from __future__ import annotations

import hashlib
import math
import re
import secrets
import time
from dataclasses import dataclass, field
from enum import Enum
from typing import Optional, Sequence

from action_kernel import ToolCall, ToolResult


_CONTROL_TEXT_RE = re.compile(r"[\x00-\x1f\x7f]")
_DIGEST_RE = re.compile(r"^[a-f0-9]{64}$")
_PLAN_ID_RE = re.compile(r"^[A-Za-z0-9_-]{16,128}$")
_MAX_COMMAND_CHARS = 2_000
_MAX_SUMMARY_CHARS = 1_000
_MAX_PLAN_STEPS = 8


class ContractValidationError(ValueError):
    """Raised when data cannot cross the trusted action contract boundary."""


class PlanLane(str, Enum):
    FAST = "fast"
    AGENT = "agent"


@dataclass(frozen=True)
class CommandLatencyTrace:
    """Monotonic stage boundaries for one voice-driven action."""

    utterance_ended_at: float
    final_asr_started_at: float
    final_asr_completed_at: float
    command_issued_at: float
    plan_created_at: float
    acknowledged_at: float
    execution_started_at: float
    verification_completed_at: float

    def __post_init__(self) -> None:
        names = (
            "utterance_ended_at",
            "final_asr_started_at",
            "final_asr_completed_at",
            "command_issued_at",
            "plan_created_at",
            "acknowledged_at",
            "execution_started_at",
            "verification_completed_at",
        )
        values = tuple(
            _validated_timestamp(name, getattr(self, name)) for name in names
        )
        if any(later < earlier for earlier, later in zip(values, values[1:])):
            raise ContractValidationError("action latency stages are out of order")
        for name, value in zip(names, values):
            object.__setattr__(self, name, value)

    @staticmethod
    def _milliseconds(started_at: float, completed_at: float) -> int:
        return max(0, round((completed_at - started_at) * 1000))

    def metrics(self) -> dict[str, int]:
        return {
            "utterance_to_asr_start_ms": self._milliseconds(
                self.utterance_ended_at, self.final_asr_started_at
            ),
            "final_asr_ms": self._milliseconds(
                self.final_asr_started_at, self.final_asr_completed_at
            ),
            "asr_to_plan_ms": self._milliseconds(
                self.final_asr_completed_at, self.plan_created_at
            ),
            "plan_to_ack_ms": self._milliseconds(
                self.plan_created_at, self.acknowledged_at
            ),
            "ack_to_execute_ms": self._milliseconds(
                self.acknowledged_at, self.execution_started_at
            ),
            "execute_to_verify_ms": self._milliseconds(
                self.execution_started_at, self.verification_completed_at
            ),
            "utterance_to_ack_ms": self._milliseconds(
                self.utterance_ended_at, self.acknowledged_at
            ),
            "total_ms": self._milliseconds(
                self.utterance_ended_at, self.verification_completed_at
            ),
        }


def _validated_identity(name: str, value: str) -> str:
    if not isinstance(value, str):
        raise ContractValidationError(f"{name} must be text")
    normalized = value.strip()
    if (
        not normalized
        or len(normalized) > 200
        or _CONTROL_TEXT_RE.search(normalized)
    ):
        raise ContractValidationError(f"invalid {name}")
    return normalized


def _validated_timestamp(name: str, value: float) -> float:
    try:
        normalized = float(value)
    except (TypeError, ValueError) as exc:
        raise ContractValidationError(f"invalid {name}") from exc
    if not math.isfinite(normalized) or normalized < 0:
        raise ContractValidationError(f"invalid {name}")
    return normalized


@dataclass(frozen=True)
class VerifiedCommand:
    """One final ASR transcript bound to a verified speaker task and turn."""

    text: str
    task_id: str
    turn_id: str
    principal_id: str
    action_epoch: int
    issued_at: float
    _digest: str = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.text, str):
            raise ContractValidationError("command text must be text")
        text = self.text.strip()
        if (
            not text
            or len(text) > _MAX_COMMAND_CHARS
            or _CONTROL_TEXT_RE.search(text)
        ):
            raise ContractValidationError("invalid command text")
        if isinstance(self.action_epoch, bool) or not isinstance(
            self.action_epoch, int
        ) or self.action_epoch < 0:
            raise ContractValidationError("invalid action_epoch")
        task_id = _validated_identity("task_id", self.task_id)
        turn_id = _validated_identity("turn_id", self.turn_id)
        principal_id = _validated_identity("principal_id", self.principal_id)
        issued_at = _validated_timestamp("issued_at", self.issued_at)
        digest_payload = "\n".join(
            (
                task_id,
                turn_id,
                principal_id,
                str(self.action_epoch),
                text,
            )
        )
        object.__setattr__(self, "text", text)
        object.__setattr__(self, "task_id", task_id)
        object.__setattr__(self, "turn_id", turn_id)
        object.__setattr__(self, "principal_id", principal_id)
        object.__setattr__(self, "issued_at", issued_at)
        object.__setattr__(
            self,
            "_digest",
            hashlib.sha256(digest_payload.encode("utf-8")).hexdigest(),
        )

    def digest(self) -> str:
        return self._digest


@dataclass(frozen=True)
class ActionPlan:
    """An inert, identity-bound sequence of typed capability calls."""

    plan_id: str
    command_digest: str
    task_id: str
    turn_id: str
    principal_id: str
    lane: PlanLane
    steps: tuple[ToolCall, ...]
    summary: str
    created_at: float
    _digest: str = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.plan_id, str) or not _PLAN_ID_RE.fullmatch(
            self.plan_id
        ):
            raise ContractValidationError("invalid plan_id")
        if not isinstance(self.command_digest, str) or not _DIGEST_RE.fullmatch(
            self.command_digest
        ):
            raise ContractValidationError("invalid command_digest")
        task_id = _validated_identity("task_id", self.task_id)
        turn_id = _validated_identity("turn_id", self.turn_id)
        principal_id = _validated_identity("principal_id", self.principal_id)
        if not isinstance(self.lane, PlanLane):
            raise ContractValidationError("invalid plan lane")
        steps = tuple(self.steps)
        if not 1 <= len(steps) <= _MAX_PLAN_STEPS or any(
            not isinstance(step, ToolCall) for step in steps
        ):
            raise ContractValidationError("invalid plan steps")
        if not isinstance(self.summary, str):
            raise ContractValidationError("plan summary must be text")
        summary = self.summary.strip()
        if (
            not summary
            or len(summary) > _MAX_SUMMARY_CHARS
            or _CONTROL_TEXT_RE.search(summary)
        ):
            raise ContractValidationError("invalid plan summary")
        created_at = _validated_timestamp("created_at", self.created_at)
        step_digests = "\n".join(step.digest() for step in steps)
        digest_payload = "\n".join(
            (
                self.plan_id,
                self.command_digest,
                task_id,
                turn_id,
                principal_id,
                self.lane.value,
                summary,
                step_digests,
            )
        )
        object.__setattr__(self, "task_id", task_id)
        object.__setattr__(self, "turn_id", turn_id)
        object.__setattr__(self, "principal_id", principal_id)
        object.__setattr__(self, "steps", steps)
        object.__setattr__(self, "summary", summary)
        object.__setattr__(self, "created_at", created_at)
        object.__setattr__(
            self,
            "_digest",
            hashlib.sha256(digest_payload.encode("utf-8")).hexdigest(),
        )

    @classmethod
    def from_command(
        cls,
        command: VerifiedCommand,
        *,
        lane: PlanLane,
        steps: Sequence[ToolCall],
        summary: str,
        plan_id: Optional[str] = None,
        created_at: Optional[float] = None,
    ) -> "ActionPlan":
        if not isinstance(command, VerifiedCommand):
            raise ContractValidationError("plan requires a verified command")
        timestamp = time.monotonic() if created_at is None else created_at
        timestamp = _validated_timestamp("created_at", timestamp)
        if timestamp < command.issued_at:
            raise ContractValidationError("plan predates verified command")
        return cls(
            plan_id or secrets.token_urlsafe(18),
            command.digest(),
            command.task_id,
            command.turn_id,
            command.principal_id,
            lane,
            tuple(steps),
            summary,
            timestamp,
        )

    def digest(self) -> str:
        return self._digest

    def is_bound_to(self, command: VerifiedCommand) -> bool:
        return (
            isinstance(command, VerifiedCommand)
            and self.command_digest == command.digest()
            and self.task_id == command.task_id
            and self.turn_id == command.turn_id
            and self.principal_id == command.principal_id
            and self.created_at >= command.issued_at
        )


@dataclass(frozen=True)
class ExecutionResult:
    """Plan-level outcome derived only from normalized per-step ToolResult values."""

    plan_id: str
    lane: PlanLane
    success: bool
    verified: bool
    results: tuple[ToolResult, ...]
    started_at: float
    completed_at: float
    duration_ms: int
    message: str
    error: Optional[str]

    @classmethod
    def from_tool_results(
        cls,
        plan: ActionPlan,
        results: Sequence[ToolResult],
        *,
        started_at: float,
        completed_at: Optional[float] = None,
    ) -> "ExecutionResult":
        if not isinstance(plan, ActionPlan):
            raise ContractValidationError("execution requires an action plan")
        started = _validated_timestamp("started_at", started_at)
        completed = _validated_timestamp(
            "completed_at",
            time.monotonic() if completed_at is None else completed_at,
        )
        if completed < started:
            raise ContractValidationError("execution completed before it started")
        normalized_results = tuple(results)
        if any(not isinstance(result, ToolResult) for result in normalized_results):
            raise ContractValidationError("invalid execution results")
        complete = len(normalized_results) == len(plan.steps)
        success = complete and bool(normalized_results) and all(
            result.success and result.verified and bool(result.evidence)
            for result in normalized_results
        )
        if success:
            error = None
        elif not complete:
            error = next(
                (
                    result.error
                    for result in normalized_results
                    if result.error is not None
                ),
                "incomplete_plan",
            )
        else:
            error = next(
                (
                    result.error
                    for result in normalized_results
                    if result.error is not None
                ),
                "verification_missing",
            )
        message = (
            normalized_results[-1].message
            if normalized_results
            else "任务没有产生执行结果。"
        )
        return cls(
            plan.plan_id,
            plan.lane,
            success,
            success,
            normalized_results,
            started,
            completed,
            max(0, round((completed - started) * 1000)),
            message,
            error,
        )
