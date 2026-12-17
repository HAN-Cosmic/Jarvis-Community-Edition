"""Capability-gated macOS Accessibility adapter.

The planner never receives a PID, AX path, or raw element reference.  It can
only use short-lived opaque handles minted after a trusted observation.  Every
side effect rebinds the exact application instance and element fingerprint.
"""

from __future__ import annotations

import hashlib
import json
import math
import platform
import re
import secrets
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Protocol

from action_kernel import (
    ActionAuthorization,
    ActionKernel,
    ExecutionContext,
    RiskLevel,
    ToolDefinition,
    ToolCall,
    ToolResult,
)
from macos_helper import resolve_accessibility_helper_path


_BUNDLE_ID_RE = re.compile(r"^[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+$")
_HANDLE_RE = re.compile(r"^[A-Za-z0-9_-]{24,160}$")
_CONTROL_TEXT_RE = re.compile(r"[\x00-\x1f\x7f]")
_EDITABLE_ROLES = frozenset({"AXTextArea", "AXTextField", "AXComboBox"})
_BLOCKED_LABEL_TERMS = (
    "delete",
    "erase",
    "remove",
    "purchase",
    "buy",
    "pay",
    "send",
    "install",
    "uninstall",
    "password",
    "account",
    "security",
    "删除",
    "移除",
    "清除",
    "购买",
    "付款",
    "支付",
    "发送",
    "安装",
    "卸载",
    "密码",
    "账号",
    "账户",
    "安全设置",
)

DEFAULT_ACCESSIBILITY_BUNDLE_ALLOWLIST = frozenset(
    {
        "com.apple.Notes",
        "com.apple.TextEdit",
        "com.google.Chrome",
        "com.netease.163music",
    }
)


class AccessibilityPortError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class AccessibilityPort(Protocol):
    def snapshot_application(self, bundle_id: str) -> Mapping[str, Any]: ...

    def perform(
        self,
        *,
        bundle_id: str,
        pid: int,
        launch_time: float,
        path: tuple[int, ...],
        signature: Mapping[str, str],
        action: str,
        value: Optional[str] = None,
    ) -> Mapping[str, Any]: ...


class NativeAccessibilityPort:
    """Fixed-protocol bridge to the native AX helper; never invokes a shell."""

    def __init__(
        self,
        helper_path: Optional[Path] = None,
        *,
        system: Optional[str] = None,
        timeout: float = 4.0,
    ):
        root = Path(__file__).resolve().parents[1]
        self._helper_path = helper_path or resolve_accessibility_helper_path(
            project_root=root
        )
        self._system = system or platform.system()
        self._timeout = max(0.5, min(float(timeout), 10.0))

    def snapshot_application(self, bundle_id: str) -> Mapping[str, Any]:
        return self._request({"operation": "snapshot", "bundle_id": bundle_id})

    def perform(
        self,
        *,
        bundle_id: str,
        pid: int,
        launch_time: float,
        path: tuple[int, ...],
        signature: Mapping[str, str],
        action: str,
        value: Optional[str] = None,
    ) -> Mapping[str, Any]:
        payload: dict[str, Any] = {
            "operation": "perform",
            "bundle_id": bundle_id,
            "pid": pid,
            "launch_time": launch_time,
            "path": list(path),
            "signature": dict(signature),
            "action": action,
        }
        if value is not None:
            payload["value"] = value
        return self._request(payload)

    def _request(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        if self._system != "Darwin":
            raise AccessibilityPortError("unsupported_platform")
        if not self._helper_path.is_file():
            raise AccessibilityPortError("helper_unavailable")
        try:
            completed = subprocess.run(
                [str(self._helper_path)],
                input=json.dumps(payload, ensure_ascii=False, allow_nan=False),
                text=True,
                capture_output=True,
                timeout=self._timeout,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise AccessibilityPortError("helper_failed") from None
        if completed.returncode != 0 or len(completed.stdout.encode("utf-8")) > 1_000_000:
            raise AccessibilityPortError("helper_failed")
        try:
            result = json.loads(completed.stdout)
        except (TypeError, json.JSONDecodeError):
            raise AccessibilityPortError("invalid_helper_response") from None
        if not isinstance(result, dict) or set(result) - {"ok", "error", "data"}:
            raise AccessibilityPortError("invalid_helper_response")
        if result.get("ok") is not True:
            error = result.get("error")
            if not isinstance(error, str) or not error:
                error = "helper_failed"
            raise AccessibilityPortError(error[:100])
        data = result.get("data")
        if not isinstance(data, dict):
            raise AccessibilityPortError("invalid_helper_response")
        return data


@dataclass(frozen=True)
class _Identity:
    task_id: str
    turn_id: str
    principal_id: str
    authorization_token: str

    @classmethod
    def from_context(cls, context: ExecutionContext) -> "_Identity":
        return cls(
            context.task_id,
            context.turn_id,
            context.principal_id,
            context.authorization_token,
        )

    def matches(self, context: ExecutionContext) -> bool:
        return self == _Identity.from_context(context)


@dataclass(frozen=True)
class _AppCapability:
    identity: _Identity
    expires_at: float
    bundle_id: str
    pid: int
    launch_time: float
    app_name: str


@dataclass(frozen=True)
class _ElementCapability:
    identity: _Identity
    expires_at: float
    bundle_id: str
    pid: int
    launch_time: float
    path: tuple[int, ...]
    signature: Mapping[str, str]
    role: str
    name: str
    actions: tuple[str, ...]
    value: str


Clock = Callable[[], float]
TokenFactory = Callable[[], str]


class AccessibilityAdapter:
    """Registers closed-schema AX tools on the shared local policy kernel."""

    def __init__(
        self,
        kernel: ActionKernel,
        *,
        port: Optional[AccessibilityPort] = None,
        allowed_bundle_ids: frozenset[str] = DEFAULT_ACCESSIBILITY_BUNDLE_ALLOWLIST,
        clock: Clock = time.monotonic,
        token_factory: TokenFactory = lambda: secrets.token_urlsafe(32),
        capability_ttl: float = 20.0,
    ):
        self._kernel = kernel
        self._port = port or NativeAccessibilityPort()
        self._allowed_bundle_ids = frozenset(allowed_bundle_ids)
        if not self._allowed_bundle_ids or any(
            not isinstance(item, str) or not _BUNDLE_ID_RE.fullmatch(item)
            for item in self._allowed_bundle_ids
        ):
            raise ValueError("invalid accessibility bundle allowlist")
        self._clock = clock
        self._token_factory = token_factory
        self._capability_ttl = max(1.0, min(float(capability_ttl), 30.0))
        self._apps: dict[str, _AppCapability] = {}
        self._elements: dict[str, _ElementCapability] = {}
        self._lock = threading.RLock()
        self._register_tools()

    def _register_tools(self) -> None:
        definitions = (
            ToolDefinition(
                "macos.accessibility.observe_app",
                RiskLevel.READ_ONLY,
                self._observe_app,
                self._validate_observe_app,
                "Observe one allowlisted macOS application instance",
            ),
            ToolDefinition(
                "macos.accessibility.find_elements",
                RiskLevel.READ_ONLY,
                self._find_elements,
                self._validate_find_elements,
                "Find semantic controls within one bound application",
            ),
            ToolDefinition(
                "macos.accessibility.press",
                RiskLevel.CONFIRMATION_REQUIRED,
                self._press,
                self._validate_press,
                "Press one bound non-sensitive AX control and verify a state transition",
            ),
            ToolDefinition(
                "macos.accessibility.set_value",
                RiskLevel.CONFIRMATION_REQUIRED,
                self._set_value,
                self._validate_set_value,
                "Set one bound editable AX control and verify its value",
            ),
            ToolDefinition(
                "macos.accessibility.insert_text",
                RiskLevel.CONFIRMATION_REQUIRED,
                self._insert_text,
                self._validate_set_value,
                "Insert text at the selection of one bound editable AX control",
            ),
        )
        for definition in definitions:
            self._kernel.register(definition)

    def invalidate(
        self,
        *,
        task_id: Optional[str] = None,
        turn_id: Optional[str] = None,
    ) -> None:
        with self._lock:
            self._apps = {
                token: record
                for token, record in self._apps.items()
                if not self._matches_scope(record.identity, task_id, turn_id)
            }
            self._elements = {
                token: record
                for token, record in self._elements.items()
                if not self._matches_scope(record.identity, task_id, turn_id)
            }

    def prepare_focused_text_insert(
        self,
        *,
        bundle_id: str,
        value: str,
        authorization: ActionAuthorization,
    ) -> ToolCall:
        """Bind one unique focused editor before the HUD takes foreground."""
        validation_error = self._validate_set_value(
            {"element_handle": "capability_000000000000000000000000", "value": value}
        )
        if validation_error:
            raise AccessibilityPortError(validation_error)
        if bundle_id not in self._allowed_bundle_ids:
            raise AccessibilityPortError("bundle_not_allowed")
        if not self._kernel.authorization_is_valid(authorization):
            raise AccessibilityPortError("authorization_required")
        context = ExecutionContext(
            authorization.task_id,
            authorization.turn_id,
            authorization.principal_id,
            authorization.token,
            authorization.expires_at,
        )
        snapshot = self._validated_snapshot(
            self._port.snapshot_application(bundle_id), bundle_id=bundle_id
        )
        candidates = [
            item
            for item in snapshot["elements"]
            if item["focused"]
            and item["enabled"]
            and item["role"] in _EDITABLE_ROLES
            and "AXInsertText" in item["actions"]
        ]
        if len(candidates) != 1:
            raise AccessibilityPortError("focused_editor_not_unique")
        item = candidates[0]
        name = self._element_name(item)
        if self._dangerous_label(name):
            raise AccessibilityPortError("blocked_sensitive_control")
        token = self._new_token()
        record = _ElementCapability(
            _Identity.from_context(context),
            self._expires_at(context),
            bundle_id,
            snapshot["pid"],
            snapshot["launch_time"],
            item["path"],
            item["signature"],
            item["role"],
            name,
            item["actions"],
            item["value"],
        )
        with self._lock:
            self._elements[token] = record
        return ToolCall(
            "macos.accessibility.insert_text",
            {"element_handle": token, "value": value},
        )

    @staticmethod
    def _matches_scope(
        identity: _Identity,
        task_id: Optional[str],
        turn_id: Optional[str],
    ) -> bool:
        return (
            (task_id is None or identity.task_id == task_id)
            and (turn_id is None or identity.turn_id == turn_id)
        )

    def _new_token(self) -> str:
        token = self._token_factory()
        if not isinstance(token, str) or not _HANDLE_RE.fullmatch(token):
            raise ValueError("token factory returned an invalid capability")
        return token

    def _expires_at(self, context: ExecutionContext) -> float:
        return min(
            context.authorization_expires_at,
            self._clock() + self._capability_ttl,
        )

    def _validate_observe_app(self, arguments: Mapping[str, Any]) -> Optional[str]:
        if set(arguments) != {"bundle_id"}:
            return "unexpected_arguments"
        bundle_id = arguments.get("bundle_id")
        if not isinstance(bundle_id, str) or bundle_id not in self._allowed_bundle_ids:
            return "bundle_not_allowed"
        return None

    @staticmethod
    def _validate_find_elements(arguments: Mapping[str, Any]) -> Optional[str]:
        if set(arguments) not in ({"app_handle", "name"}, {"app_handle", "name", "role"}):
            return "unexpected_arguments"
        if not isinstance(arguments.get("app_handle"), str) or not _HANDLE_RE.fullmatch(arguments["app_handle"]):
            return "invalid_app_handle"
        name = arguments.get("name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 200 or _CONTROL_TEXT_RE.search(name):
            return "invalid_element_name"
        role = arguments.get("role")
        if role is not None and (
            not isinstance(role, str)
            or not re.fullmatch(r"AX[A-Za-z]+", role)
        ):
            return "invalid_element_role"
        return None

    @staticmethod
    def _validate_press(arguments: Mapping[str, Any]) -> Optional[str]:
        if set(arguments) != {"element_handle", "postcondition"}:
            return "unexpected_arguments"
        handle = arguments.get("element_handle")
        if not isinstance(handle, str) or not _HANDLE_RE.fullmatch(handle):
            return "invalid_element_handle"
        postcondition = arguments.get("postcondition")
        if not isinstance(postcondition, Mapping) or set(postcondition) != {"kind", "role", "name"}:
            return "invalid_postcondition"
        if postcondition.get("kind") != "element_present":
            return "invalid_postcondition"
        role = postcondition.get("role")
        name = postcondition.get("name")
        if not isinstance(role, str) or not re.fullmatch(r"AX[A-Za-z]+", role):
            return "invalid_postcondition"
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 200 or _CONTROL_TEXT_RE.search(name):
            return "invalid_postcondition"
        return None

    @staticmethod
    def _validate_set_value(arguments: Mapping[str, Any]) -> Optional[str]:
        if set(arguments) != {"element_handle", "value"}:
            return "unexpected_arguments"
        handle = arguments.get("element_handle")
        value = arguments.get("value")
        if not isinstance(handle, str) or not _HANDLE_RE.fullmatch(handle):
            return "invalid_element_handle"
        if (
            not isinstance(value, str)
            or not 1 <= len(value) <= 500
            or _CONTROL_TEXT_RE.search(value)
        ):
            return "invalid_input_value"
        return None

    def _observe_app(
        self,
        arguments: Mapping[str, Any],
        context: ExecutionContext,
        cancel_event: Optional[threading.Event],
    ) -> ToolResult:
        if self._cancelled(cancel_event):
            return ToolResult.rejected("操作已取消。", error="cancelled")
        bundle_id = str(arguments["bundle_id"])
        try:
            snapshot = self._validated_snapshot(
                self._port.snapshot_application(bundle_id), bundle_id=bundle_id
            )
        except AccessibilityPortError as exc:
            return self._port_failure(exc.code)
        if self._cancelled(cancel_event):
            return ToolResult.rejected("观察结果已取消。", error="cancelled")
        token = self._new_token()
        record = _AppCapability(
            _Identity.from_context(context),
            self._expires_at(context),
            bundle_id,
            snapshot["pid"],
            snapshot["launch_time"],
            snapshot["app_name"],
        )
        with self._lock:
            self._apps[token] = record
        observation = {
            "app_handle": token,
            "bundle_id": bundle_id,
            "app_name": record.app_name,
            "frontmost": snapshot["frontmost"],
            "window_count": snapshot["window_count"],
            "element_count": len(snapshot["elements"]),
            "truncated": snapshot["truncated"],
        }
        return ToolResult(
            True,
            True,
            "已绑定并观察目标应用。",
            observation=observation,
            evidence=(
                {
                    "kind": "accessibility_app_snapshot",
                    "bundle_id": bundle_id,
                    "app_instance": self._app_instance_digest(record),
                    "trusted": True,
                },
            ),
        )

    def _find_elements(
        self,
        arguments: Mapping[str, Any],
        context: ExecutionContext,
        cancel_event: Optional[threading.Event],
    ) -> ToolResult:
        app = self._get_app(str(arguments["app_handle"]), context)
        if app is None:
            return ToolResult.rejected("应用句柄无效或已过期。", error="stale_app_handle")
        if self._cancelled(cancel_event):
            return ToolResult.rejected("操作已取消。", error="cancelled")
        try:
            snapshot = self._validated_snapshot(
                self._port.snapshot_application(app.bundle_id),
                bundle_id=app.bundle_id,
                expected_app=app,
            )
        except AccessibilityPortError as exc:
            return self._port_failure(exc.code)
        needle = str(arguments["name"]).strip().casefold()
        expected_role = arguments.get("role")
        matches = []
        for element in snapshot["elements"]:
            if expected_role is not None and element["role"] != expected_role:
                continue
            haystack = "\n".join(
                (element["title"], element["description"], element["identifier"])
            ).casefold()
            if needle not in haystack:
                continue
            token = self._new_token()
            name = self._element_name(element)
            record = _ElementCapability(
                app.identity,
                min(app.expires_at, self._expires_at(context)),
                app.bundle_id,
                app.pid,
                app.launch_time,
                element["path"],
                element["signature"],
                element["role"],
                name,
                element["actions"],
                element["value"],
            )
            with self._lock:
                self._elements[token] = record
            matches.append(
                {
                    "element_handle": token,
                    "role": record.role,
                    "name": record.name,
                    "enabled": element["enabled"],
                    "focused": element["focused"],
                    "actions": list(record.actions),
                }
            )
            if len(matches) >= 10:
                break
        return ToolResult(
            True,
            True,
            "已完成目标应用内的语义控件查找。",
            observation={
                "app_handle": str(arguments["app_handle"]),
                "matches": matches,
                "match_count": len(matches),
                "truncated": snapshot["truncated"],
            },
            evidence=(
                {
                    "kind": "accessibility_element_query",
                    "app_instance": self._app_instance_digest(app),
                    "query": str(arguments["name"]).strip(),
                    "role": expected_role,
                    "match_count": len(matches),
                },
            ),
        )

    def _press(
        self,
        arguments: Mapping[str, Any],
        context: ExecutionContext,
        cancel_event: Optional[threading.Event],
    ) -> ToolResult:
        handle = str(arguments["element_handle"])
        element = self._reserve_element(handle, context)
        if element is None:
            return ToolResult.rejected("控件句柄无效、已过期或已使用。", error="stale_element_handle")
        if "AXPress" not in element.actions:
            return ToolResult.rejected("目标控件不支持安全点击。", error="action_not_supported")
        if self._dangerous_label(element.name):
            return ToolResult.rejected("高影响控件被本地策略阻断。", error="blocked_sensitive_control")
        postcondition = dict(arguments["postcondition"])
        try:
            before = self._validated_snapshot(
                self._port.snapshot_application(element.bundle_id),
                bundle_id=element.bundle_id,
                expected_element=element,
            )
        except AccessibilityPortError as exc:
            return self._port_failure(exc.code)
        if self._postcondition_matches(before, postcondition):
            return ToolResult.rejected(
                "操作前目标状态已经成立，未执行点击。",
                error="postcondition_already_true",
            )
        if self._cancelled(cancel_event):
            return ToolResult.rejected("操作已取消。", error="cancelled")
        try:
            self._port.perform(
                bundle_id=element.bundle_id,
                pid=element.pid,
                launch_time=element.launch_time,
                path=element.path,
                signature=element.signature,
                action="press",
            )
            after = self._validated_snapshot(
                self._port.snapshot_application(element.bundle_id),
                bundle_id=element.bundle_id,
                expected_app=element,
            )
        except AccessibilityPortError as exc:
            return self._port_failure(exc.code)
        if self._cancelled(cancel_event):
            return ToolResult.rejected("点击后任务已取消，状态未知。", error="cancelled_after_dispatch")
        if not self._postcondition_matches(after, postcondition):
            return ToolResult(
                False,
                False,
                "控件已点击，但没有观察到要求的后置状态。",
                error="postcondition_failed",
            )
        return ToolResult(
            True,
            True,
            "已点击绑定控件并验证界面状态变化。",
            observation={
                "role": element.role,
                "name": element.name,
                "postcondition": postcondition,
            },
            evidence=(
                {
                    "kind": "accessibility_state_transition",
                    "app_instance": self._app_instance_digest(element),
                    "target": self._element_digest(element),
                    "postcondition": postcondition,
                },
            ),
        )

    def _set_value(
        self,
        arguments: Mapping[str, Any],
        context: ExecutionContext,
        cancel_event: Optional[threading.Event],
    ) -> ToolResult:
        element = self._reserve_element(str(arguments["element_handle"]), context)
        if element is None:
            return ToolResult.rejected("控件句柄无效、已过期或已使用。", error="stale_element_handle")
        value = str(arguments["value"])
        if element.role not in _EDITABLE_ROLES or "AXSetValue" not in element.actions:
            return ToolResult.rejected("目标控件不是允许输入的文本控件。", error="not_editable")
        if self._dangerous_label(element.name) or element.role == "AXSecureTextField":
            return ToolResult.rejected("敏感输入目标被本地策略阻断。", error="blocked_sensitive_control")
        if element.value == value:
            return ToolResult.rejected("目标文本已经相同，未重复输入。", error="postcondition_already_true")
        if self._cancelled(cancel_event):
            return ToolResult.rejected("操作已取消。", error="cancelled")
        try:
            result = self._port.perform(
                bundle_id=element.bundle_id,
                pid=element.pid,
                launch_time=element.launch_time,
                path=element.path,
                signature=element.signature,
                action="set_value",
                value=value,
            )
        except AccessibilityPortError as exc:
            return self._port_failure(exc.code)
        if self._cancelled(cancel_event):
            return ToolResult.rejected("输入后任务已取消，状态未知。", error="cancelled_after_dispatch")
        observed = result.get("value")
        if not isinstance(observed, str) or observed != value:
            return ToolResult(
                False,
                False,
                "已尝试输入，但无法验证目标文本。",
                error="postcondition_failed",
            )
        value_digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
        return ToolResult(
            True,
            True,
            "已在绑定控件中输入并验证文本。",
            observation={
                "role": element.role,
                "name": element.name,
                "value_length": len(value),
                "value_sha256": value_digest,
            },
            evidence=(
                {
                    "kind": "accessibility_value_verified",
                    "app_instance": self._app_instance_digest(element),
                    "target": self._element_digest(element),
                    "value_length": len(value),
                    "value_sha256": value_digest,
                },
            ),
        )

    def _insert_text(
        self,
        arguments: Mapping[str, Any],
        context: ExecutionContext,
        cancel_event: Optional[threading.Event],
    ) -> ToolResult:
        element = self._reserve_element(str(arguments["element_handle"]), context)
        if element is None:
            return ToolResult.rejected("控件句柄无效、已过期或已使用。", error="stale_element_handle")
        value = str(arguments["value"])
        if (
            element.role not in _EDITABLE_ROLES
            or "AXInsertText" not in element.actions
            or self._dangerous_label(element.name)
        ):
            return ToolResult.rejected("目标控件不允许插入文本。", error="not_editable")
        if self._cancelled(cancel_event):
            return ToolResult.rejected("操作已取消。", error="cancelled")
        try:
            result = self._port.perform(
                bundle_id=element.bundle_id,
                pid=element.pid,
                launch_time=element.launch_time,
                path=element.path,
                signature=element.signature,
                action="insert_text",
                value=value,
            )
        except AccessibilityPortError as exc:
            return self._port_failure(exc.code)
        if self._cancelled(cancel_event):
            return ToolResult.rejected("输入后任务已取消，状态未知。", error="cancelled_after_dispatch")
        if result.get("verified") is not True:
            return ToolResult(
                False,
                False,
                "已尝试插入文本，但无法验证编辑结果。",
                error="postcondition_failed",
            )
        document_length = result.get("document_length")
        if isinstance(document_length, bool) or not isinstance(document_length, int) or document_length < len(value):
            return ToolResult.rejected("原生助手返回了无效验证结果。", error="invalid_helper_response")
        value_digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
        return ToolResult(
            True,
            True,
            "已向绑定编辑控件插入并验证文本。",
            observation={
                "role": element.role,
                "name": element.name,
                "inserted_length": len(value),
                "inserted_sha256": value_digest,
                "document_length": document_length,
            },
            evidence=(
                {
                    "kind": "accessibility_text_insert_verified",
                    "app_instance": self._app_instance_digest(element),
                    "target": self._element_digest(element),
                    "inserted_length": len(value),
                    "inserted_sha256": value_digest,
                    "document_length": document_length,
                },
            ),
        )

    def _get_app(
        self, token: str, context: ExecutionContext
    ) -> Optional[_AppCapability]:
        with self._lock:
            record = self._apps.get(token)
        if (
            record is None
            or not record.identity.matches(context)
            or self._clock() > record.expires_at
        ):
            return None
        return record

    def _reserve_element(
        self, token: str, context: ExecutionContext
    ) -> Optional[_ElementCapability]:
        with self._lock:
            record = self._elements.get(token)
            if (
                record is None
                or not record.identity.matches(context)
                or self._clock() > record.expires_at
            ):
                return None
            self._elements.pop(token, None)
        return record

    @staticmethod
    def _cancelled(cancel_event: Optional[threading.Event]) -> bool:
        return cancel_event is not None and cancel_event.is_set()

    @staticmethod
    def _dangerous_label(value: str) -> bool:
        normalized = re.sub(r"\s+", "", value).casefold()
        return any(term in normalized for term in _BLOCKED_LABEL_TERMS)

    @staticmethod
    def _element_name(element: Mapping[str, Any]) -> str:
        return next(
            (
                str(element[key]).strip()
                for key in ("title", "description", "identifier")
                if str(element.get(key, "")).strip()
            ),
            "Unnamed control",
        )

    @staticmethod
    def _postcondition_matches(
        snapshot: Mapping[str, Any], postcondition: Mapping[str, Any]
    ) -> bool:
        role = str(postcondition["role"])
        name = str(postcondition["name"]).strip().casefold()
        return any(
            element["role"] == role
            and name
            in "\n".join(
                (element["title"], element["description"], element["identifier"])
            ).casefold()
            for element in snapshot["elements"]
        )

    @staticmethod
    def _app_instance_digest(record: Any) -> str:
        payload = f"{record.bundle_id}\n{record.pid}\n{record.launch_time:.6f}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _element_digest(record: _ElementCapability) -> str:
        payload = json.dumps(
            {
                "app": AccessibilityAdapter._app_instance_digest(record),
                "path": list(record.path),
                "signature": dict(record.signature),
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    @staticmethod
    def _port_failure(code: str) -> ToolResult:
        messages = {
            "accessibility_denied": "请先为 Jarvis 宿主开启辅助功能权限。",
            "app_not_running": "目标应用当前没有运行。",
            "ambiguous_app_instance": "目标应用存在多个无法区分的实例。",
            "stale_app": "目标应用已经重启或发生变化。",
            "stale_element": "目标控件已经变化，操作已停止。",
            "helper_unavailable": "macOS Accessibility 原生助手尚未构建。",
            "focused_editor_not_unique": "请先在目标应用中明确聚焦一个可编辑文本区域。",
        }
        return ToolResult.rejected(
            messages.get(code, "macOS Accessibility 操作未能安全完成。"),
            error=code,
        )

    @staticmethod
    def _validated_snapshot(
        raw: Mapping[str, Any],
        *,
        bundle_id: str,
        expected_app: Optional[Any] = None,
        expected_element: Optional[_ElementCapability] = None,
    ) -> Mapping[str, Any]:
        if not isinstance(raw, Mapping):
            raise AccessibilityPortError("invalid_helper_response")
        required = {
            "trusted",
            "bundle_id",
            "pid",
            "launch_time",
            "app_name",
            "frontmost",
            "window_count",
            "truncated",
            "elements",
        }
        if set(raw) != required or raw.get("trusted") is not True or raw.get("bundle_id") != bundle_id:
            raise AccessibilityPortError("invalid_helper_response")
        pid = raw.get("pid")
        launch_time = raw.get("launch_time")
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
            raise AccessibilityPortError("invalid_helper_response")
        if not isinstance(launch_time, (int, float)) or not math.isfinite(float(launch_time)) or launch_time <= 0:
            raise AccessibilityPortError("invalid_helper_response")
        bound_app = expected_app if expected_app is not None else expected_element
        if bound_app is not None and (
            pid != bound_app.pid
            or abs(float(launch_time) - bound_app.launch_time) > 0.001
        ):
            raise AccessibilityPortError("stale_app")
        app_name = raw.get("app_name")
        if (
            not isinstance(app_name, str)
            or not app_name
            or len(app_name) > 200
            or _CONTROL_TEXT_RE.search(app_name)
        ):
            raise AccessibilityPortError("invalid_helper_response")
        if not isinstance(raw.get("frontmost"), bool) or isinstance(raw.get("window_count"), bool) or not isinstance(raw.get("window_count"), int):
            raise AccessibilityPortError("invalid_helper_response")
        if not isinstance(raw.get("truncated"), bool) or not isinstance(raw.get("elements"), list) or len(raw["elements"]) > 512:
            raise AccessibilityPortError("invalid_helper_response")
        elements = tuple(AccessibilityAdapter._validated_element(item) for item in raw["elements"])
        if expected_element is not None and not any(
            item["path"] == expected_element.path
            and item["signature"] == expected_element.signature
            for item in elements
        ):
            raise AccessibilityPortError("stale_element")
        return {
            "trusted": True,
            "bundle_id": bundle_id,
            "pid": pid,
            "launch_time": float(launch_time),
            "app_name": app_name,
            "frontmost": raw["frontmost"],
            "window_count": raw["window_count"],
            "truncated": raw["truncated"],
            "elements": elements,
        }

    @staticmethod
    def _validated_element(raw: Any) -> Mapping[str, Any]:
        if not isinstance(raw, Mapping) or set(raw) != {
            "path",
            "role",
            "subrole",
            "title",
            "description",
            "identifier",
            "value",
            "enabled",
            "focused",
            "actions",
            "signature",
        }:
            raise AccessibilityPortError("invalid_helper_response")
        path = raw["path"]
        if not isinstance(path, list) or len(path) > 20 or any(
            isinstance(item, bool) or not isinstance(item, int) or item < 0 or item > 10_000
            for item in path
        ):
            raise AccessibilityPortError("invalid_helper_response")
        strings = {}
        for key in ("role", "subrole", "title", "description", "identifier", "value"):
            value = raw[key]
            if not isinstance(value, str) or len(value) > 500 or _CONTROL_TEXT_RE.search(value):
                raise AccessibilityPortError("invalid_helper_response")
            strings[key] = value
        if not re.fullmatch(r"AX[A-Za-z]+", strings["role"]):
            raise AccessibilityPortError("invalid_helper_response")
        actions = raw["actions"]
        if not isinstance(actions, list) or len(actions) > 50 or any(
            not isinstance(item, str) or not re.fullmatch(r"AX[A-Za-z]+", item)
            for item in actions
        ):
            raise AccessibilityPortError("invalid_helper_response")
        signature = raw["signature"]
        if not isinstance(signature, Mapping) or set(signature) != {"role", "subrole", "title", "description", "identifier"}:
            raise AccessibilityPortError("invalid_helper_response")
        if any(signature[key] != strings[key] for key in signature):
            raise AccessibilityPortError("invalid_helper_response")
        if not isinstance(raw["enabled"], bool) or not isinstance(raw["focused"], bool):
            raise AccessibilityPortError("invalid_helper_response")
        return {
            **strings,
            "path": tuple(path),
            "enabled": raw["enabled"],
            "focused": raw["focused"],
            "actions": tuple(actions),
            "signature": dict(signature),
        }


def register_accessibility_tools(
    kernel: ActionKernel,
    **kwargs: Any,
) -> AccessibilityAdapter:
    return AccessibilityAdapter(kernel, **kwargs)
