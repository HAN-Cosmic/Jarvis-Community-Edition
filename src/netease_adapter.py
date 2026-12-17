"""Narrow, verified NetEase Cloud Music automation adapter."""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from action_kernel import (
    ActionKernel,
    ExecutionContext,
    RiskLevel,
    ToolDefinition,
    ToolResult,
)


_PROJECT_DIR = Path(__file__).resolve().parent.parent
_DEFAULT_HELPER = _PROJECT_DIR / ".tools" / "netease_music_control"
_CONTROL_TEXT_RE = re.compile(r"[\x00-\x1f\x7f]")
Runner = Callable[[list[str], float], subprocess.CompletedProcess[str]]


def _default_runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


class NetEaseMusicAdapter:
    """Expose only artist/song search operations to the action kernel."""

    def __init__(
        self,
        *,
        helper_path: Path = _DEFAULT_HELPER,
        runner: Runner = _default_runner,
        timeout: float = 18.0,
    ):
        self.helper_path = Path(helper_path)
        self.runner = runner
        self.timeout = max(3.0, min(float(timeout), 20.0))

    @staticmethod
    def validate(arguments: Mapping[str, Any]) -> Optional[str]:
        if set(arguments) != {"artist", "song"}:
            return "unexpected_arguments"
        artist = arguments.get("artist")
        song = arguments.get("song")
        if not isinstance(artist, str) or not 1 <= len(artist) <= 80:
            return "invalid_artist"
        if not isinstance(song, str) or not 1 <= len(song) <= 120:
            return "invalid_song"
        if _CONTROL_TEXT_RE.search(artist) or _CONTROL_TEXT_RE.search(song):
            return "control_characters_not_allowed"
        return None

    def _run(
        self,
        arguments: Mapping[str, Any],
        _context: ExecutionContext,
        cancel_event: Optional[threading.Event],
        *,
        play: bool,
    ) -> ToolResult:
        if cancel_event is not None and cancel_event.is_set():
            return ToolResult.rejected("操作已取消。", error="cancelled")
        if not self.helper_path.is_file() or not os.access(self.helper_path, os.X_OK):
            return ToolResult.rejected(
                "网易云本机执行器尚未构建。", error="helper_unavailable"
            )

        artist = str(arguments["artist"])
        song = str(arguments["song"])
        argv = [
            str(self.helper_path),
            "--artist",
            artist,
            "--song",
            song,
        ]
        if not play:
            argv.append("--search-only")
        try:
            completed = self.runner(argv, self.timeout)
        except subprocess.TimeoutExpired:
            return ToolResult.rejected(
                "网易云操作超时，未确认目标状态。", error="operation_timeout"
            )
        except Exception:
            return ToolResult.rejected(
                "网易云本机执行器启动失败。", error="helper_failed"
            )

        payload: Mapping[str, Any] = {}
        for line in reversed((completed.stdout or "").splitlines()):
            try:
                decoded = json.loads(line)
            except (TypeError, json.JSONDecodeError):
                continue
            if isinstance(decoded, dict):
                payload = decoded
                break

        if completed.returncode != 0 or payload.get("ok") is not True:
            error = str(payload.get("error") or "operation_failed")[:120]
            messages = {
                "accessibility_required": "请先为 Jarvis Accessibility Helper 开启辅助功能权限。",
                "screen_capture_unavailable": "无法读取网易云窗口，未执行后续操作。",
                "search_not_verified": "没有在网易云中验证到对应歌手和歌曲。",
                "playback_not_verified": "已找到搜索结果，但没有验证到歌曲正在播放。",
            }
            return ToolResult.rejected(
                messages.get(error, "网易云操作未能完成。"), error=error
            )

        if (
            payload.get("verified") is not True
            or payload.get("artist") != artist
            or payload.get("song") != song
        ):
            return ToolResult.rejected(
                "网易云返回的验证结果与当前指令不一致。",
                error="verification_mismatch",
            )

        operation = "playback" if play else "search"
        return ToolResult(
            True,
            True,
            (
                f"已在网易云播放 {artist} 的《{song}》。"
                if play
                else f"已在网易云搜索 {artist} 的《{song}》。"
            ),
            observation={"artist": artist, "song": song, "operation": operation},
            evidence=(
                {
                    "kind": "netease_window_ocr",
                    "ok": True,
                    "operation": operation,
                    "window_id": payload.get("window_id"),
                },
            ),
        )

    def search(
        self,
        arguments: Mapping[str, Any],
        context: ExecutionContext,
        cancel_event: Optional[threading.Event],
    ) -> ToolResult:
        return self._run(arguments, context, cancel_event, play=False)

    def search_and_play(
        self,
        arguments: Mapping[str, Any],
        context: ExecutionContext,
        cancel_event: Optional[threading.Event],
    ) -> ToolResult:
        return self._run(arguments, context, cancel_event, play=True)


def register_netease_tools(
    kernel: ActionKernel,
    *,
    adapter: Optional[NetEaseMusicAdapter] = None,
) -> NetEaseMusicAdapter:
    resolved = adapter or NetEaseMusicAdapter()
    kernel.register(
        ToolDefinition(
            "netease.search",
            RiskLevel.REVERSIBLE,
            resolved.search,
            resolved.validate,
            "Search one explicit artist and song in NetEase Cloud Music",
        )
    )
    kernel.register(
        ToolDefinition(
            "netease.search_and_play",
            RiskLevel.REVERSIBLE,
            resolved.search_and_play,
            resolved.validate,
            "Search and play one explicit artist and song in NetEase Cloud Music",
        )
    )
    return resolved
