"""Typed, verified lifecycle capabilities for a small macOS app catalog."""

from __future__ import annotations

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
    ToolResult,
)
from macos_helper import resolve_accessibility_helper_path


_HANDLE_RE = re.compile(r"^[A-Za-z0-9_-]{24,160}$")


@dataclass(frozen=True)
class ApplicationDefinition:
    app_id: str
    display_name: str
    bundle_id: str
    path: str


DEFAULT_APPLICATION_CATALOG = {
    item.app_id: item
    for item in (
        ApplicationDefinition(
            "notes", "Notes", "com.apple.Notes", "/System/Applications/Notes.app"
        ),
        ApplicationDefinition(
            "textedit", "TextEdit", "com.apple.TextEdit", "/System/Applications/TextEdit.app"
        ),
        ApplicationDefinition(
            "chrome", "Google Chrome", "com.google.Chrome", "/Applications/Google Chrome.app"
        ),
        ApplicationDefinition(
            "netease_music", "网易云音乐", "com.netease.163music", "/Applications/网易云音乐.app"
        ),
    )
}


class ApplicationPortError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class ApplicationPort(Protocol):
    def state(self, bundle_id: str) -> Mapping[str, Any]: ...
    def open(self, bundle_id: str, path: str) -> Mapping[str, Any]: ...
    def activate(self, bundle_id: str, pid: int, launch_time: float) -> Mapping[str, Any]: ...
    def quit(self, bundle_id: str, pid: int, launch_time: float) -> Mapping[str, Any]: ...


class NativeApplicationPort:
    def __init__(
        self,
        helper_path: Optional[Path] = None,
        *,
        system: Optional[str] = None,
        timeout: float = 7.0,
    ):
        root = Path(__file__).resolve().parents[1]
        self._helper_path = helper_path or resolve_accessibility_helper_path(
            project_root=root
        )
        self._system = system or platform.system()
        self._timeout = max(1.0, min(float(timeout), 10.0))

    def state(self, bundle_id: str) -> Mapping[str, Any]:
        return self._request({"operation": "app_state", "bundle_id": bundle_id})

    def open(self, bundle_id: str, path: str) -> Mapping[str, Any]:
        return self._request(
            {"operation": "open_app", "bundle_id": bundle_id, "path": path}
        )

    def activate(self, bundle_id: str, pid: int, launch_time: float) -> Mapping[str, Any]:
        return self._request(
            {
                "operation": "activate_app",
                "bundle_id": bundle_id,
                "pid": pid,
                "launch_time": launch_time,
            }
        )

    def quit(self, bundle_id: str, pid: int, launch_time: float) -> Mapping[str, Any]:
        return self._request(
            {
                "operation": "quit_app",
                "bundle_id": bundle_id,
                "pid": pid,
                "launch_time": launch_time,
            }
        )

    def _request(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        if self._system != "Darwin":
            raise ApplicationPortError("unsupported_platform")
        if not self._helper_path.is_file():
            raise ApplicationPortError("helper_unavailable")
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
            raise ApplicationPortError("helper_failed") from None
        if completed.returncode != 0 or len(completed.stdout.encode("utf-8")) > 64_000:
            raise ApplicationPortError("helper_failed")
        try:
            response = json.loads(completed.stdout)
        except json.JSONDecodeError:
            raise ApplicationPortError("invalid_helper_response") from None
        if not isinstance(response, dict) or set(response) - {"ok", "error", "data"}:
            raise ApplicationPortError("invalid_helper_response")
        if response.get("ok") is not True:
            error = response.get("error")
            raise ApplicationPortError(error if isinstance(error, str) else "helper_failed")
        data = response.get("data")
        if not isinstance(data, dict):
            raise ApplicationPortError("invalid_helper_response")
        return data


@dataclass(frozen=True)
class _AppHandle:
    task_id: str
    turn_id: str
    principal_id: str
    authorization_token: str
    expires_at: float
    definition: ApplicationDefinition
    pid: int
    launch_time: float

    def matches(self, context: ExecutionContext) -> bool:
        return (
            self.task_id == context.task_id
            and self.turn_id == context.turn_id
            and self.principal_id == context.principal_id
            and self.authorization_token == context.authorization_token
        )


Clock = Callable[[], float]
TokenFactory = Callable[[], str]


class ApplicationLifecycleAdapter:
    def __init__(
        self,
        kernel: ActionKernel,
        *,
        port: Optional[ApplicationPort] = None,
        catalog: Mapping[str, ApplicationDefinition] = DEFAULT_APPLICATION_CATALOG,
        clock: Clock = time.monotonic,
        token_factory: TokenFactory = lambda: secrets.token_urlsafe(32),
        capability_ttl: float = 20.0,
    ):
        self._kernel = kernel
        self._port = port or NativeApplicationPort()
        self._catalog = dict(catalog)
        if not self._catalog or any(key != value.app_id for key, value in self._catalog.items()):
            raise ValueError("invalid application catalog")
        self._clock = clock
        self._token_factory = token_factory
        self._capability_ttl = max(1.0, min(float(capability_ttl), 30.0))
        self._handles: dict[str, _AppHandle] = {}
        self._lock = threading.RLock()
        kernel.register(
            ToolDefinition(
                "macos.app.open",
                RiskLevel.REVERSIBLE,
                self._open,
                self._validate_open,
                "Open and verify one application from the local catalog",
            )
        )
        kernel.register(
            ToolDefinition(
                "macos.app.activate",
                RiskLevel.REVERSIBLE,
                self._activate,
                self._validate_handle,
                "Activate one bound application instance",
            )
        )
        kernel.register(
            ToolDefinition(
                "macos.app.quit",
                RiskLevel.CONFIRMATION_REQUIRED,
                self._quit,
                self._validate_handle,
                "Quit one bound application instance after physical confirmation",
            )
        )

    def invalidate(self, *, task_id: Optional[str] = None, turn_id: Optional[str] = None) -> None:
        with self._lock:
            self._handles = {
                token: record
                for token, record in self._handles.items()
                if not (
                    (task_id is None or record.task_id == task_id)
                    and (turn_id is None or record.turn_id == turn_id)
                )
            }

    def prepare_running_app(
        self,
        *,
        app_id: str,
        authorization: ActionAuthorization,
    ) -> str:
        """Bind one existing catalog app instance before HUD confirmation."""
        definition = self._catalog.get(app_id)
        if definition is None:
            raise ApplicationPortError("app_not_allowed")
        if not self._kernel.authorization_is_valid(authorization):
            raise ApplicationPortError("authorization_required")
        raw = self._port.state(definition.bundle_id)
        state = self._validated_running_state(raw, definition.bundle_id)
        context = ExecutionContext(
            authorization.task_id,
            authorization.turn_id,
            authorization.principal_id,
            authorization.token,
            authorization.expires_at,
        )
        return self._store_handle(definition, state, context)

    def _validate_open(self, arguments: Mapping[str, Any]) -> Optional[str]:
        if set(arguments) != {"app_id"}:
            return "unexpected_arguments"
        app_id = arguments.get("app_id")
        if not isinstance(app_id, str) or app_id not in self._catalog:
            return "app_not_allowed"
        return None

    @staticmethod
    def _validate_handle(arguments: Mapping[str, Any]) -> Optional[str]:
        if set(arguments) != {"app_handle"}:
            return "unexpected_arguments"
        value = arguments.get("app_handle")
        if not isinstance(value, str) or not _HANDLE_RE.fullmatch(value):
            return "invalid_app_handle"
        return None

    def _open(self, arguments, context, cancel_event) -> ToolResult:
        if cancel_event is not None and cancel_event.is_set():
            return ToolResult.rejected("操作已取消。", error="cancelled")
        definition = self._catalog[str(arguments["app_id"])]
        try:
            state = self._validated_running_state(
                self._port.open(definition.bundle_id, definition.path),
                definition.bundle_id,
            )
        except ApplicationPortError as exc:
            return self._failure(exc.code)
        if not state["frontmost"]:
            return ToolResult.rejected(
                "应用已启动，但未成为前台目标。", error="postcondition_failed"
            )
        if cancel_event is not None and cancel_event.is_set():
            return ToolResult.rejected("应用启动后任务已取消。", error="cancelled_after_dispatch")
        token = self._store_handle(definition, state, context)
        return ToolResult(
            True,
            True,
            f"已打开并验证 {definition.display_name}。",
            observation={
                "app_handle": token,
                "app_id": definition.app_id,
                "display_name": definition.display_name,
                "frontmost": state["frontmost"],
            },
            evidence=(
                {
                    "kind": "macos_application_running",
                    "app_id": definition.app_id,
                    "instance": self._instance_digest(definition.bundle_id, state["pid"], state["launch_time"]),
                    "frontmost": state["frontmost"],
                },
            ),
        )

    def _activate(self, arguments, context, cancel_event) -> ToolResult:
        record = self._get_handle(str(arguments["app_handle"]), context, consume=False)
        if record is None:
            return ToolResult.rejected("应用句柄无效或已过期。", error="stale_app_handle")
        if cancel_event is not None and cancel_event.is_set():
            return ToolResult.rejected("操作已取消。", error="cancelled")
        try:
            state = self._validated_running_state(
                self._port.activate(record.definition.bundle_id, record.pid, record.launch_time),
                record.definition.bundle_id,
                expected=record,
            )
        except ApplicationPortError as exc:
            return self._failure(exc.code)
        if not state["frontmost"]:
            return ToolResult.rejected("应用未成为前台目标。", error="postcondition_failed")
        return ToolResult(
            True,
            True,
            f"已激活并验证 {record.definition.display_name}。",
            observation={"app_handle": str(arguments["app_handle"]), "frontmost": True},
            evidence=({"kind": "macos_application_frontmost", "app_id": record.definition.app_id, "instance": self._instance_digest(record.definition.bundle_id, record.pid, record.launch_time)},),
        )

    def _quit(self, arguments, context, cancel_event) -> ToolResult:
        record = self._get_handle(str(arguments["app_handle"]), context, consume=True)
        if record is None:
            return ToolResult.rejected("应用句柄无效、已过期或已使用。", error="stale_app_handle")
        if cancel_event is not None and cancel_event.is_set():
            return ToolResult.rejected("操作已取消。", error="cancelled")
        try:
            state = self._port.quit(record.definition.bundle_id, record.pid, record.launch_time)
        except ApplicationPortError as exc:
            return self._failure(exc.code)
        if set(state) != {"bundle_id", "running"} or state.get("bundle_id") != record.definition.bundle_id or state.get("running") is not False:
            return ToolResult.rejected("应用退出状态无法验证。", error="postcondition_failed")
        return ToolResult(
            True,
            True,
            f"已退出并验证 {record.definition.display_name}。",
            observation={"app_id": record.definition.app_id, "running": False},
            evidence=({"kind": "macos_application_stopped", "app_id": record.definition.app_id, "instance": self._instance_digest(record.definition.bundle_id, record.pid, record.launch_time)},),
        )

    def _store_handle(self, definition, state, context) -> str:
        token = self._token_factory()
        if not isinstance(token, str) or not _HANDLE_RE.fullmatch(token):
            raise ValueError("token factory returned invalid app handle")
        record = _AppHandle(
            context.task_id,
            context.turn_id,
            context.principal_id,
            context.authorization_token,
            min(context.authorization_expires_at, self._clock() + self._capability_ttl),
            definition,
            state["pid"],
            state["launch_time"],
        )
        with self._lock:
            self._handles[token] = record
        return token

    def _get_handle(self, token, context, *, consume):
        with self._lock:
            record = self._handles.get(token)
            if record is None or not record.matches(context) or self._clock() > record.expires_at:
                return None
            if consume:
                self._handles.pop(token, None)
        return record

    @staticmethod
    def _validated_running_state(raw, bundle_id, expected=None):
        required = {"bundle_id", "running", "pid", "launch_time", "app_name", "frontmost"}
        if not isinstance(raw, Mapping) or set(raw) != required or raw.get("bundle_id") != bundle_id or raw.get("running") is not True:
            raise ApplicationPortError("invalid_helper_response")
        pid = raw.get("pid")
        launch_time = raw.get("launch_time")
        if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0 or not isinstance(launch_time, (int, float)) or not math.isfinite(float(launch_time)):
            raise ApplicationPortError("invalid_helper_response")
        if not isinstance(raw.get("frontmost"), bool) or not isinstance(raw.get("app_name"), str):
            raise ApplicationPortError("invalid_helper_response")
        if expected is not None and (pid != expected.pid or abs(float(launch_time) - expected.launch_time) > 0.001):
            raise ApplicationPortError("stale_app")
        return {**raw, "launch_time": float(launch_time)}

    @staticmethod
    def _instance_digest(bundle_id, pid, launch_time):
        import hashlib
        return hashlib.sha256(f"{bundle_id}\n{pid}\n{launch_time:.6f}".encode()).hexdigest()

    @staticmethod
    def _failure(code):
        messages = {
            "helper_unavailable": "macOS 应用执行助手尚未构建。",
            "invalid_application": "目标应用不在受控目录或安装路径不匹配。",
            "stale_app": "目标应用实例已经变化。",
            "postcondition_failed": "没有观察到要求的应用状态。",
        }
        return ToolResult.rejected(messages.get(code, "应用操作未能安全完成。"), error=code)


def register_application_tools(kernel: ActionKernel, **kwargs: Any) -> ApplicationLifecycleAdapter:
    return ApplicationLifecycleAdapter(kernel, **kwargs)
