"""Typed, capability-gated execution core for local computer actions.

The language model can propose :class:`ToolCall` values.  It cannot mint the
opaque capabilities required to execute them.  Capabilities are created only
by the trusted voice/HUD host after speaker verification and, where needed,
physical confirmation.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Any, Callable, Mapping, Optional, Sequence


_TOOL_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z][a-z0-9_]*)+$")
_ARGUMENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]*$")
_MAX_SERIALIZED_ARGUMENTS = 16_384
_MAX_SERIALIZED_RESULT = 65_536


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-finite JSON constant: {value}")


def _strict_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def _freeze_json(value: Any) -> Any:
    if isinstance(value, dict):
        return MappingProxyType({key: _freeze_json(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_freeze_json(item) for item in value)
    return value


def _thaw_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {key: _thaw_json(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_thaw_json(item) for item in value]
    return value


def _canonical_json(value: Any, *, max_bytes: int) -> tuple[Any, str]:
    try:
        serialized = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("value must contain strict JSON data") from exc
    if len(serialized.encode("utf-8")) > max_bytes:
        raise ValueError("serialized value is too large")
    parsed = json.loads(
        serialized,
        object_pairs_hook=_strict_object,
        parse_constant=_reject_json_constant,
    )
    return parsed, serialized


class RiskLevel(str, Enum):
    READ_ONLY = "read_only"
    REVERSIBLE = "reversible"
    CONFIRMATION_REQUIRED = "confirmation_required"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class ToolCall:
    """A requested action represented as inert, deeply immutable JSON data."""

    name: str
    arguments: Mapping[str, Any] = field(default_factory=dict)
    _canonical_arguments: str = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not _TOOL_NAME_RE.fullmatch(self.name):
            raise ValueError("invalid tool name")
        if not isinstance(self.arguments, Mapping):
            raise ValueError("tool arguments must be an object")
        if len(self.arguments) > 16:
            raise ValueError("too many tool arguments")
        if any(
            not isinstance(key, str) or not _ARGUMENT_NAME_RE.fullmatch(key)
            for key in self.arguments
        ):
            raise ValueError("invalid tool argument name")
        parsed, serialized = _canonical_json(
            dict(self.arguments), max_bytes=_MAX_SERIALIZED_ARGUMENTS
        )
        if not isinstance(parsed, dict):
            raise ValueError("tool arguments must be an object")
        object.__setattr__(self, "arguments", _freeze_json(parsed))
        object.__setattr__(self, "_canonical_arguments", serialized)

    @classmethod
    def from_json(cls, payload: str) -> "ToolCall":
        """Parse a raw planner payload without duplicate-key/NaN ambiguity."""
        if not isinstance(payload, str) or len(payload.encode("utf-8")) > 20_000:
            raise ValueError("invalid tool-call payload")
        try:
            decoded = json.loads(
                payload,
                object_pairs_hook=_strict_object,
                parse_constant=_reject_json_constant,
            )
        except (TypeError, json.JSONDecodeError, ValueError) as exc:
            raise ValueError("invalid strict JSON tool call") from exc
        if not isinstance(decoded, dict) or set(decoded) != {"name", "arguments"}:
            raise ValueError("tool call must contain only name and arguments")
        return cls(decoded["name"], decoded["arguments"])

    def mutable_arguments(self) -> dict[str, Any]:
        return _thaw_json(self.arguments)

    def digest(self) -> str:
        payload = f'{self.name}\n{self._canonical_arguments}'
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class PolicyDecision:
    allowed: bool
    requires_confirmation: bool
    risk: RiskLevel
    reason: str


@dataclass(frozen=True)
class ToolResult:
    """A successful result is valid only with fresh postcondition evidence."""

    success: bool
    verified: bool
    message: str
    observation: Mapping[str, Any] = field(default_factory=dict)
    evidence: tuple[Mapping[str, Any], ...] = ()
    error: Optional[str] = None

    @classmethod
    def rejected(cls, message: str, *, error: str) -> "ToolResult":
        return cls(False, False, message, error=error)


ArgumentValidator = Callable[[Mapping[str, Any]], Optional[str]]
Clock = Callable[[], float]
TokenIssuer = Callable[[], str]


@dataclass(frozen=True)
class ToolDefinition:
    name: str
    risk: RiskLevel
    handler: ToolHandler
    validate: ArgumentValidator
    description: str
    enabled: bool = True


@dataclass(frozen=True)
class TraceEntry:
    sequence: int
    task_id: Optional[str]
    turn_id: Optional[str]
    principal_id: Optional[str]
    tool: str
    arguments: Mapping[str, Any]
    decision: PolicyDecision
    started_at: float
    duration_ms: int
    result: ToolResult


@dataclass(frozen=True)
class ActionAuthorization:
    """Opaque authority for one verified speaker task and turn."""

    token: str
    task_id: str
    turn_id: str
    principal_id: str
    expires_at: float


@dataclass(frozen=True)
class ConfirmationGrant:
    """Opaque, one-use HUD approval for one exact ToolCall digest."""

    token: str
    task_id: str
    turn_id: str
    expires_at: float


@dataclass(frozen=True)
class ExecutionContext:
    """Trusted identity context derived from an active authorization."""

    task_id: str
    turn_id: str
    principal_id: str
    authorization_token: str
    authorization_expires_at: float


ToolHandler = Callable[
    [Mapping[str, Any], ExecutionContext, Optional[threading.Event]],
    ToolResult,
]


class ActionKernel:
    """Single owner for tool schemas, policy, authorization, and evidence."""

    def __init__(
        self,
        *,
        max_plan_steps: int = 8,
        clock: Clock = time.monotonic,
        token_issuer: TokenIssuer = lambda: secrets.token_urlsafe(32),
    ):
        self.max_plan_steps = max(1, min(int(max_plan_steps), 16))
        self._clock = clock
        self._token_issuer = token_issuer
        self._tools: dict[str, ToolDefinition] = {}
        self._trace: list[TraceEntry] = []
        self._authorizations: dict[str, tuple[str, str, str, float]] = {}
        self._confirmations: dict[str, tuple[str, str, str, str, float]] = {}
        self._lock = threading.RLock()

    def register(self, definition: ToolDefinition) -> None:
        if not _TOOL_NAME_RE.fullmatch(definition.name):
            raise ValueError("invalid registered tool name")
        with self._lock:
            if definition.name in self._tools:
                raise ValueError(f"duplicate tool: {definition.name}")
            self._tools[definition.name] = definition

    def preview(self, call: ToolCall) -> PolicyDecision:
        definition = self._tools.get(call.name)
        if definition is None:
            return PolicyDecision(False, False, RiskLevel.BLOCKED, "unknown_tool")
        if not definition.enabled or definition.risk is RiskLevel.BLOCKED:
            return PolicyDecision(False, False, RiskLevel.BLOCKED, "tool_disabled")
        try:
            validation_error = definition.validate(call.mutable_arguments())
        except Exception:
            validation_error = "argument_validation_failed"
        if validation_error:
            return PolicyDecision(False, False, definition.risk, validation_error)
        return PolicyDecision(
            True,
            definition.risk is RiskLevel.CONFIRMATION_REQUIRED,
            definition.risk,
            "allowed",
        )

    def issue_action_authorization(
        self,
        *,
        task_id: str,
        turn_id: str,
        principal_id: str,
        ttl_seconds: float = 30.0,
    ) -> ActionAuthorization:
        """Mint authority after the trusted host has verified the command voice."""
        for name, value in (
            ("task_id", task_id),
            ("turn_id", turn_id),
            ("principal_id", principal_id),
        ):
            if not isinstance(value, str) or not value or len(value) > 200:
                raise ValueError(f"{name} is required")
        ttl = float(ttl_seconds)
        if not math.isfinite(ttl):
            raise ValueError("ttl_seconds must be finite")
        expires_at = self._clock() + max(0.1, min(ttl, 30.0))
        token = self._new_token()
        with self._lock:
            self._authorizations[token] = (
                task_id,
                turn_id,
                principal_id,
                expires_at,
            )
        return ActionAuthorization(token, task_id, turn_id, principal_id, expires_at)

    def issue_confirmation_grant(
        self,
        call: ToolCall,
        *,
        authorization: ActionAuthorization,
        ttl_seconds: float = 15.0,
    ) -> ConfirmationGrant:
        decision = self.preview(call)
        if not decision.allowed or not decision.requires_confirmation:
            raise ValueError("tool does not require confirmation")
        if not self._authorization_is_valid(authorization):
            raise ValueError("action authorization is invalid")
        ttl = float(ttl_seconds)
        if not math.isfinite(ttl):
            raise ValueError("ttl_seconds must be finite")
        expires_at = min(
            authorization.expires_at,
            self._clock() + max(0.1, min(ttl, 15.0)),
        )
        token = self._new_token()
        with self._lock:
            self._confirmations[token] = (
                authorization.token,
                call.digest(),
                authorization.task_id,
                authorization.turn_id,
                expires_at,
            )
        return ConfirmationGrant(
            token,
            authorization.task_id,
            authorization.turn_id,
            expires_at,
        )

    def execute(
        self,
        call: ToolCall,
        *,
        authorization: Optional[ActionAuthorization],
        confirmation: Optional[ConfirmationGrant] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> ToolResult:
        return self._execute(
            call,
            authorization=authorization,
            confirmation=confirmation,
            cancel_event=cancel_event,
            preconsumed_confirmation_expires_at=None,
        )

    def _execute(
        self,
        call: ToolCall,
        *,
        authorization: Optional[ActionAuthorization],
        confirmation: Optional[ConfirmationGrant],
        cancel_event: Optional[threading.Event],
        preconsumed_confirmation_expires_at: Optional[float],
    ) -> ToolResult:
        started = self._clock()
        decision = self.preview(call)
        if not decision.allowed:
            return self._record(
                call,
                decision,
                started,
                ToolResult.rejected("操作未获本地策略授权。", error=decision.reason),
                authorization,
            )
        if not self._authorization_is_valid(authorization):
            return self._record(
                call,
                decision,
                started,
                ToolResult.rejected("本次语音授权无效或已过期。", error="authorization_required"),
                authorization,
            )
        if cancel_event is not None and cancel_event.is_set():
            return self._record(
                call,
                decision,
                started,
                ToolResult.rejected("操作已取消。", error="cancelled"),
                authorization,
            )

        # Re-evaluate immediately before the side-effect boundary.  Policy and
        # authorization failures are fail-closed, and a confirmation is consumed
        # atomically so it cannot approve a second call.
        decision = self.preview(call)
        if not decision.allowed:
            return self._record(
                call,
                decision,
                started,
                ToolResult.rejected("执行前重新校验失败。", error="precondition_changed"),
                authorization,
            )
        assert authorization is not None
        commit_error = self._commit_call(
            call,
            authorization,
            confirmation,
            confirmation_required=decision.requires_confirmation,
            preconsumed_confirmation_expires_at=(
                preconsumed_confirmation_expires_at
            ),
        )
        if commit_error:
            message = (
                "这项操作需要当轮有效的实体确认。"
                if commit_error == "confirmation_required"
                else "执行前授权已失效。"
            )
            return self._record(
                call,
                decision,
                started,
                ToolResult.rejected(message, error=commit_error),
                authorization,
            )
        if cancel_event is not None and cancel_event.is_set():
            return self._record(
                call,
                decision,
                started,
                ToolResult.rejected("操作已取消。", error="cancelled"),
                authorization,
            )

        definition = self._tools[call.name]
        context = ExecutionContext(
            authorization.task_id,
            authorization.turn_id,
            authorization.principal_id,
            authorization.token,
            authorization.expires_at,
        )
        try:
            raw_result = definition.handler(
                call.mutable_arguments(), context, cancel_event
            )
        except Exception:
            raw_result = ToolResult.rejected("本机执行器发生异常。", error="executor_error")
        result = self._normalize_result(raw_result)
        if cancel_event is not None and cancel_event.is_set():
            result = ToolResult(
                False,
                False,
                "操作在提交结果前已取消，实际状态未知。",
                observation=result.observation,
                evidence=result.evidence,
                error="cancelled_after_dispatch",
            )
        elif not self._authorization_is_valid(authorization):
            result = ToolResult(
                False,
                False,
                "操作返回时授权已失效，实际状态未知。",
                observation=result.observation,
                evidence=result.evidence,
                error="authorization_expired_after_dispatch",
            )
        elif result.success and (not result.verified or not result.evidence):
            result = ToolResult(
                False,
                False,
                "动作已发出，但无法验证是否完成。",
                observation=result.observation,
                evidence=result.evidence,
                error="verification_missing",
            )
        return self._record(call, decision, started, result, authorization)

    def execute_plan(
        self,
        calls: Sequence[ToolCall],
        *,
        authorization: Optional[ActionAuthorization],
        confirmations: Optional[Mapping[int, ConfirmationGrant]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> tuple[ToolResult, ...]:
        # Freeze caller-owned containers before policy preview.  Otherwise a
        # mutable/custom Sequence could present one digest for confirmation and
        # a different call at dispatch time.
        calls = tuple(calls)
        confirmations = dict(confirmations or {})
        if not calls or len(calls) > self.max_plan_steps:
            return (
                ToolResult.rejected(
                    "任务步骤数量不符合本地限制。", error="invalid_plan_length"
                ),
            )
        decisions = tuple(self.preview(call) for call in calls)
        if any(not decision.allowed for decision in decisions):
            first_error = next(
                decision.reason for decision in decisions if not decision.allowed
            )
            return (
                ToolResult.rejected(
                    "任务计划包含未授权步骤，未执行任何动作。",
                    error=first_error,
                ),
            )
        if not self._authorization_is_valid(authorization):
            return (
                ToolResult.rejected(
                    "任务缺少当轮语音授权，未执行任何动作。",
                    error="authorization_required",
                ),
            )
        assert authorization is not None
        confirmation_reservations = self._reserve_plan_confirmations(
            calls, decisions, authorization, confirmations
        )
        if confirmation_reservations is None:
            return (
                ToolResult.rejected(
                    "任务计划缺少有效确认，未执行任何动作。",
                    error="confirmation_required",
                ),
            )

        results: list[ToolResult] = []
        for index, call in enumerate(calls):
            if cancel_event is not None and cancel_event.is_set():
                results.append(ToolResult.rejected("任务已取消。", error="cancelled"))
                break
            result = self._execute(
                call,
                authorization=authorization,
                confirmation=None,
                cancel_event=cancel_event,
                preconsumed_confirmation_expires_at=(
                    confirmation_reservations.get(index)
                ),
            )
            results.append(result)
            if not result.success:
                break
        return tuple(results)

    def invalidate_authorizations(
        self,
        *,
        task_id: Optional[str] = None,
        turn_id: Optional[str] = None,
    ) -> None:
        """Invalidate one task/turn or all outstanding execution authority."""
        with self._lock:
            tokens_to_remove = {
                token
                for token, (stored_task, stored_turn, _principal, _expiry) in self._authorizations.items()
                if (task_id is None or stored_task == task_id)
                and (turn_id is None or stored_turn == turn_id)
            }
            for token in tokens_to_remove:
                self._authorizations.pop(token, None)
            self._confirmations = {
                token: value
                for token, value in self._confirmations.items()
                if value[0] not in tokens_to_remove
            }

    def authorization_is_valid(
        self, authorization: Optional[ActionAuthorization]
    ) -> bool:
        """Return whether a host-held action capability is currently valid."""
        return self._authorization_is_valid(authorization)

    def trace(self) -> tuple[TraceEntry, ...]:
        with self._lock:
            return tuple(self._trace)

    def _authorization_is_valid(
        self, authorization: Optional[ActionAuthorization]
    ) -> bool:
        if authorization is None:
            return False
        with self._lock:
            stored = self._authorizations.get(authorization.token)
        if stored is None:
            return False
        task_id, turn_id, principal_id, expires_at = stored
        return (
            task_id == authorization.task_id
            and turn_id == authorization.turn_id
            and principal_id == authorization.principal_id
            and authorization.expires_at == expires_at
            and self._clock() <= expires_at
        )

    def _reserve_plan_confirmations(
        self,
        calls: Sequence[ToolCall],
        decisions: Sequence[PolicyDecision],
        authorization: ActionAuthorization,
        confirmations: Mapping[int, ConfirmationGrant],
    ) -> Optional[dict[int, float]]:
        """Atomically validate and consume every confirmation before step one."""
        now = self._clock()
        with self._lock:
            stored_authorization = self._authorizations.get(authorization.token)
            if stored_authorization != (
                authorization.task_id,
                authorization.turn_id,
                authorization.principal_id,
                authorization.expires_at,
            ) or now > authorization.expires_at:
                return None
            tokens: list[str] = []
            reservations: dict[int, float] = {}
            for index, (call, decision) in enumerate(zip(calls, decisions)):
                if not decision.requires_confirmation:
                    continue
                confirmation = confirmations.get(index)
                if confirmation is None or confirmation.token in tokens:
                    return None
                stored = self._confirmations.get(confirmation.token)
                if stored is None:
                    return None
                auth_token, digest, task_id, turn_id, expires_at = stored
                if not (
                    auth_token == authorization.token
                    and digest == call.digest()
                    and task_id == authorization.task_id == confirmation.task_id
                    and turn_id == authorization.turn_id == confirmation.turn_id
                    and confirmation.expires_at == expires_at
                    and now <= expires_at
                ):
                    return None
                tokens.append(confirmation.token)
                reservations[index] = expires_at
            for token in tokens:
                self._confirmations.pop(token, None)
            return reservations

    def _commit_call(
        self,
        call: ToolCall,
        authorization: ActionAuthorization,
        confirmation: Optional[ConfirmationGrant],
        *,
        confirmation_required: bool,
        preconsumed_confirmation_expires_at: Optional[float],
    ) -> Optional[str]:
        """Linearization point for authorization and one-shot confirmation."""
        now = self._clock()
        with self._lock:
            stored_authorization = self._authorizations.get(authorization.token)
            if stored_authorization != (
                authorization.task_id,
                authorization.turn_id,
                authorization.principal_id,
                authorization.expires_at,
            ) or now > authorization.expires_at:
                return "authorization_required"
            if not confirmation_required:
                return None
            if preconsumed_confirmation_expires_at is not None:
                return (
                    None
                    if now <= preconsumed_confirmation_expires_at
                    else "confirmation_required"
                )
            if confirmation is None:
                return "confirmation_required"
            stored = self._confirmations.get(confirmation.token)
            if stored is None:
                return "confirmation_required"
            auth_token, digest, task_id, turn_id, expires_at = stored
            if not (
                auth_token == authorization.token
                and digest == call.digest()
                and task_id == authorization.task_id == confirmation.task_id
                and turn_id == authorization.turn_id == confirmation.turn_id
                and confirmation.expires_at == expires_at
                and now <= expires_at
            ):
                return "confirmation_required"
            self._confirmations.pop(confirmation.token, None)
            return None

    def _normalize_result(self, result: Any) -> ToolResult:
        if not isinstance(result, ToolResult):
            return ToolResult.rejected(
                "本机执行器返回了无效结果。", error="invalid_executor_result"
            )
        if not isinstance(result.success, bool) or not isinstance(result.verified, bool):
            return ToolResult.rejected(
                "本机执行器返回了无效结果。", error="invalid_executor_result"
            )
        if not isinstance(result.message, str) or len(result.message) > 2_000:
            return ToolResult.rejected(
                "本机执行器返回了无效结果。", error="invalid_executor_result"
            )
        try:
            observation, _ = _canonical_json(
                dict(result.observation), max_bytes=_MAX_SERIALIZED_RESULT
            )
            evidence, _ = _canonical_json(
                list(result.evidence), max_bytes=_MAX_SERIALIZED_RESULT
            )
        except (TypeError, ValueError):
            return ToolResult.rejected(
                "本机执行器返回了无效证据。", error="invalid_executor_result"
            )
        if not isinstance(observation, dict) or not isinstance(evidence, list):
            return ToolResult.rejected(
                "本机执行器返回了无效证据。", error="invalid_executor_result"
            )
        if any(not isinstance(item, dict) for item in evidence):
            return ToolResult.rejected(
                "本机执行器返回了无效证据。", error="invalid_executor_result"
            )
        error = result.error
        if error is not None and (not isinstance(error, str) or len(error) > 200):
            return ToolResult.rejected(
                "本机执行器返回了无效结果。", error="invalid_executor_result"
            )
        return ToolResult(
            result.success,
            result.verified,
            result.message,
            observation=_freeze_json(observation),
            evidence=tuple(_freeze_json(item) for item in evidence),
            error=error,
        )

    def _new_token(self) -> str:
        token = self._token_issuer()
        if not isinstance(token, str) or len(token) < 16:
            raise ValueError("token issuer returned an invalid token")
        return token

    def _record(
        self,
        call: ToolCall,
        decision: PolicyDecision,
        started_at: float,
        result: ToolResult,
        authorization: Optional[ActionAuthorization],
    ) -> ToolResult:
        duration_ms = max(0, round((self._clock() - started_at) * 1000))
        with self._lock:
            self._trace.append(
                TraceEntry(
                    sequence=len(self._trace),
                    task_id=authorization.task_id if authorization else None,
                    turn_id=authorization.turn_id if authorization else None,
                    principal_id=authorization.principal_id if authorization else None,
                    tool=call.name,
                    arguments=_freeze_json(call.mutable_arguments()),
                    decision=decision,
                    started_at=started_at,
                    duration_ms=duration_ms,
                    result=result,
                )
            )
        return result
