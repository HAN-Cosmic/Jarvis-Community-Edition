"""Capability-scoped, postcondition-verified YouTube automation.

The public tool surface never accepts a URL, DOM selector, JavaScript, window
identifier, or AppleScript.  Those values remain inside a narrow browser port.
Search results are exposed as short-lived opaque capabilities bound to one
task and one exact Chrome tab.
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
import urllib.parse
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping, Optional, Protocol

from action_kernel import (
    ActionKernel,
    ExecutionContext,
    RiskLevel,
    ToolDefinition,
    ToolResult,
)


_YOUTUBE_ORIGIN = "https://www.youtube.com"
_VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")
_HANDLE_RE = re.compile(r"^[A-Za-z0-9_-]{16,160}$")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_PLAYER_SAMPLE_INTERVAL = 0.25


class BrowserPortError(RuntimeError):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class BrowserPort(Protocol):
    """Only browser authority available to the YouTube adapter."""

    def open_normal_tab(self, url: str) -> Any: ...

    def observe_tab(self, target: Any) -> Mapping[str, Any]: ...

    def extract_search_results(self, target: Any) -> Mapping[str, Any]: ...

    def navigate(self, target: Any, url: str) -> None: ...

    def request_play(self, target: Any, expected_video_id: str) -> None: ...

    def observe_player(self, target: Any) -> Mapping[str, Any]: ...


Runner = Callable[[list[str], float], subprocess.CompletedProcess[str]]
TokenFactory = Callable[[], str]


def _default_runner(argv: list[str], timeout: float) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        argv,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


@dataclass(frozen=True)
class ChromeTarget:
    window_id: int
    tab_id: int
    mode: str = "normal"


_OPEN_NORMAL_TAB_SCRIPT = r'''on run argv
set targetUrl to item 1 of argv
tell application id "com.google.Chrome"
if not running then launch
set targetWindow to make new window
set targetTab to active tab of targetWindow
set URL of targetTab to targetUrl
return (id of targetWindow as text) & linefeed & (id of targetTab as text) & linefeed & (mode of targetWindow as text)
end tell
end run'''

_OBSERVE_BOUND_TAB_SCRIPT = r'''on run argv
set expectedWindowId to item 1 of argv
set expectedTabId to item 2 of argv
tell application id "com.google.Chrome"
set targetWindow to missing value
repeat with candidateWindow in windows
if (id of candidateWindow as text) is expectedWindowId then set targetWindow to candidateWindow
end repeat
if targetWindow is missing value then error "TARGET_CLOSED"
set targetTab to missing value
repeat with candidateTab in tabs of targetWindow
if (id of candidateTab as text) is expectedTabId then set targetTab to candidateTab
end repeat
if targetTab is missing value then error "TARGET_CLOSED"
return (URL of targetTab) & linefeed & (loading of targetTab as text)
end tell
end run'''

_EXECUTE_BOUND_JS_SCRIPT = r'''on run argv
set expectedWindowId to item 1 of argv
set expectedTabId to item 2 of argv
set fixedJavaScript to item 3 of argv
tell application id "com.google.Chrome"
set targetWindow to missing value
repeat with candidateWindow in windows
if (id of candidateWindow as text) is expectedWindowId then set targetWindow to candidateWindow
end repeat
if targetWindow is missing value then error "TARGET_CLOSED"
set targetTab to missing value
repeat with candidateTab in tabs of targetWindow
if (id of candidateTab as text) is expectedTabId then set targetTab to candidateTab
end repeat
if targetTab is missing value then error "TARGET_CLOSED"
return execute targetTab javascript fixedJavaScript
end tell
end run'''

_NAVIGATE_BOUND_TAB_SCRIPT = r'''on run argv
set expectedWindowId to item 1 of argv
set expectedTabId to item 2 of argv
set targetUrl to item 3 of argv
tell application id "com.google.Chrome"
set targetWindow to missing value
repeat with candidateWindow in windows
if (id of candidateWindow as text) is expectedWindowId then set targetWindow to candidateWindow
end repeat
if targetWindow is missing value then error "TARGET_CLOSED"
set targetTab to missing value
repeat with candidateTab in tabs of targetWindow
if (id of candidateTab as text) is expectedTabId then set targetTab to candidateTab
end repeat
if targetTab is missing value then error "TARGET_CLOSED"
set URL of targetTab to targetUrl
end tell
end run'''

_SEARCH_RESULTS_JS = r'''(function(){var root=document.querySelector('ytd-search');var excluded='ytd-ad-slot-renderer,ytd-promoted-sparkles-web-renderer,ytd-promoted-video-renderer,ytd-display-ad-renderer,ytd-in-feed-ad-layout-renderer';var rows=root?Array.from(root.querySelectorAll('ytd-item-section-renderer > #contents > ytd-video-renderer')).slice(0,20):[];var results=[];rows.forEach(function(row){if(row.closest(excluded)){return;}var link=row.querySelector('a#video-title[href^="/watch?"]');var channel=row.querySelector('ytd-channel-name a, #channel-name a');if(!link){return;}results.push({title:(link.textContent||'').trim().slice(0,200),channel:channel?(channel.textContent||'').trim().slice(0,100):'',href:(link.getAttribute('href')||'').slice(0,2048),is_ad:false});});var noResults=!!document.querySelector('ytd-search ytd-message-renderer, ytd-search #message');var status=!root?'unsupported':(results.length||noResults?'ready':(document.readyState==='complete'?'unsupported':'loading'));return JSON.stringify({schema:1,status:status,href:location.href,ready_state:document.readyState,results:results});})()'''

_REQUEST_PLAY_JS_TEMPLATE = r'''(function(expected){var current=new URL(location.href);var values=current.searchParams.getAll('v');if(current.origin!=='https://www.youtube.com'||current.pathname!=='/watch'||values.length!==1||values[0]!==expected){return JSON.stringify({ok:false,reason:'unexpected_url'});}var player=document.querySelector('#movie_player');if(!player||typeof player.getVideoData!=='function'){return JSON.stringify({ok:false,reason:'player_missing'});}var data=player.getVideoData()||{};if(data.video_id!==expected){return JSON.stringify({ok:false,reason:'video_mismatch'});}try{player.playVideo();}catch(e){return JSON.stringify({ok:false,reason:'play_failed'});}return JSON.stringify({ok:true});})(__EXPECTED_VIDEO_ID__)'''

_PLAYER_STATE_JS = r'''(function(){var player=document.querySelector('#movie_player');var video=document.querySelector('video.html5-main-video');var data=player&&typeof player.getVideoData==='function'?(player.getVideoData()||{}):{};var error=video&&video.error?String(video.error.code||'media_error'):null;return JSON.stringify({schema:1,url:location.href,content_video_id:data.video_id||'',player_found:!!player,video_found:!!video,player_state:player&&typeof player.getPlayerState==='function'?player.getPlayerState():-1,ad_showing:!!(player&&player.classList.contains('ad-showing')),paused:video?!!video.paused:true,ended:video?!!video.ended:false,ready_state:video?Number(video.readyState||0):0,current_time:video?Number(video.currentTime||0):0,unavailable:!!document.querySelector('ytd-player-error-message-renderer'),media_error:error});})()'''


class MacChromeYouTubePort:
    """AppleScript MVP bound to an exact normal Chrome window and tab."""

    def __init__(
        self,
        *,
        runner: Runner = _default_runner,
        command_timeout: float = 5.0,
    ):
        self._runner = runner
        self.command_timeout = max(1.0, min(float(command_timeout), 15.0))

    def _run_script(self, script: str, *arguments: str) -> str:
        argv = ["/usr/bin/osascript", "-e", script, "--", *arguments]
        try:
            completed = self._runner(argv, self.command_timeout)
        except subprocess.TimeoutExpired as exc:
            raise BrowserPortError("browser_automation_timeout") from exc
        except Exception as exc:
            raise BrowserPortError("browser_automation_failed") from exc
        if completed.returncode != 0:
            error_text = (completed.stderr or "").lower()
            if "target_closed" in error_text:
                raise BrowserPortError("target_closed")
            if "-1743" in error_text or "not authorized" in error_text:
                raise BrowserPortError("permission_denied")
            if (
                "javascript from apple events" in error_text
                or "executing javascript through applescript" in error_text
            ):
                raise BrowserPortError("js_automation_disabled")
            raise BrowserPortError("browser_automation_failed")
        return (completed.stdout or "").strip()

    def _run_bound_js(self, target: ChromeTarget, source: str) -> Mapping[str, Any]:
        output = self._run_script(
            _EXECUTE_BOUND_JS_SCRIPT,
            str(target.window_id),
            str(target.tab_id),
            source,
        )
        try:
            decoded = json.loads(output)
        except (TypeError, json.JSONDecodeError) as exc:
            raise BrowserPortError("invalid_browser_payload") from exc
        if not isinstance(decoded, dict):
            raise BrowserPortError("invalid_browser_payload")
        return decoded

    def open_normal_tab(self, url: str) -> ChromeTarget:
        output = self._run_script(_OPEN_NORMAL_TAB_SCRIPT, url)
        lines = output.splitlines()
        if len(lines) != 3 or lines[2].strip().lower() != "normal":
            raise BrowserPortError("invalid_browser_target")
        try:
            return ChromeTarget(int(lines[0]), int(lines[1]))
        except ValueError as exc:
            raise BrowserPortError("invalid_browser_target") from exc

    def observe_tab(self, target: ChromeTarget) -> Mapping[str, Any]:
        try:
            output = self._run_script(
                _OBSERVE_BOUND_TAB_SCRIPT,
                str(target.window_id),
                str(target.tab_id),
            )
        except BrowserPortError as exc:
            if exc.code == "target_closed":
                return {
                    "exists": False,
                    "mode": target.mode,
                    "url": "",
                    "loading": False,
                    "ready_state": "complete",
                }
            raise
        lines = output.splitlines()
        if len(lines) < 2:
            raise BrowserPortError("invalid_browser_payload")
        loading = lines[-1].strip().lower() == "true"
        return {
            "exists": True,
            "mode": target.mode,
            "url": "\n".join(lines[:-1]).strip(),
            "loading": loading,
            "ready_state": "loading" if loading else "complete",
        }

    def extract_search_results(self, target: ChromeTarget) -> Mapping[str, Any]:
        return self._run_bound_js(target, _SEARCH_RESULTS_JS)

    def navigate(self, target: ChromeTarget, url: str) -> None:
        self._run_script(
            _NAVIGATE_BOUND_TAB_SCRIPT,
            str(target.window_id),
            str(target.tab_id),
            url,
        )

    def request_play(self, target: ChromeTarget, expected_video_id: str) -> None:
        if not _VIDEO_ID_RE.fullmatch(expected_video_id):
            raise BrowserPortError("invalid_video_id")
        # Bind URL, player identity, and the play side effect inside one browser
        # evaluation.  A tab change between a separate observe and play call
        # must never cause a different video to start.
        source = _REQUEST_PLAY_JS_TEMPLATE.replace(
            "__EXPECTED_VIDEO_ID__", json.dumps(expected_video_id)
        )
        result = self._run_bound_js(target, source)
        if result.get("ok") is not True:
            raise BrowserPortError(str(result.get("reason") or "play_request_failed"))

    def observe_player(self, target: ChromeTarget) -> Mapping[str, Any]:
        return self._run_bound_js(target, _PLAYER_STATE_JS)


@dataclass(frozen=True)
class _PrivateVideo:
    title: str
    channel: str
    canonical_url: str
    video_id: str


@dataclass
class _SearchSnapshot:
    handle: str
    task_id: str
    turn_id: str
    principal_id: str
    authorization_token: str
    query: str
    target: Any
    canonical_url: str
    created_at: float
    expires_at: float
    generation: int = 0
    result_ids: set[str] = field(default_factory=set)
    consumed: bool = False


@dataclass(frozen=True)
class _ResultCapability:
    result_id: str
    search_handle: str
    generation: int
    video: _PrivateVideo
    expires_at: float


class YouTubeAdapter:
    """Safe semantic adapter; active-tab state is never an authority boundary."""

    def __init__(
        self,
        *,
        system: Optional[str] = None,
        browser_port: Optional[BrowserPort] = None,
        clock: Any = time,
        token_factory: TokenFactory = lambda: secrets.token_urlsafe(24),
        timeout: float = 10.0,
        search_ttl: float = 300.0,
        result_ttl: float = 60.0,
    ):
        self.system = system or platform.system()
        self._port = browser_port or MacChromeYouTubePort()
        self._now = clock.monotonic if hasattr(clock, "monotonic") else clock
        self._sleep = clock.sleep if hasattr(clock, "sleep") else time.sleep
        self._token_factory = token_factory
        self.timeout = max(0.2, min(float(timeout), 30.0))
        self.search_ttl = max(1.0, min(float(search_ttl), 600.0))
        self.result_ttl = max(1.0, min(float(result_ttl), 120.0))
        self._searches: dict[str, _SearchSnapshot] = {}
        self._results: dict[str, _ResultCapability] = {}
        self._lock = threading.RLock()

    def register(self, kernel: ActionKernel) -> None:
        kernel.register(
            ToolDefinition(
                "youtube.search",
                RiskLevel.REVERSIBLE,
                self._search_tool,
                self._validate_search,
                "Search YouTube in one bound Chrome tab",
            )
        )
        kernel.register(
            ToolDefinition(
                "youtube.list_results",
                RiskLevel.READ_ONLY,
                self._list_tool,
                self._validate_list,
                "List opaque organic results from one search capability",
            )
        )
        kernel.register(
            ToolDefinition(
                "youtube.play_result",
                RiskLevel.REVERSIBLE,
                self._play_tool,
                self._validate_play,
                "Play and verify one opaque result capability",
            )
        )
        kernel.register(
            ToolDefinition(
                "youtube.search_and_play",
                RiskLevel.REVERSIBLE,
                self._search_and_play_tool,
                self._validate_search_and_play,
                "Search and play one explicit organic result index",
            )
        )

    @staticmethod
    def _validate_query(query: Any) -> bool:
        return (
            isinstance(query, str)
            and 1 <= len(query.strip()) <= 120
            and _CONTROL_RE.search(query) is None
        )

    @classmethod
    def _validate_search(cls, arguments: Mapping[str, Any]) -> Optional[str]:
        if set(arguments) != {"query"}:
            return "unexpected_arguments"
        return None if cls._validate_query(arguments.get("query")) else "invalid_query"

    @staticmethod
    def _validate_list(arguments: Mapping[str, Any]) -> Optional[str]:
        if not {"search_handle"} <= set(arguments) <= {"search_handle", "limit"}:
            return "unexpected_arguments"
        handle = arguments.get("search_handle")
        limit = arguments.get("limit", 5)
        if not isinstance(handle, str) or not _HANDLE_RE.fullmatch(handle):
            return "invalid_search_handle"
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 5:
            return "limit_out_of_range"
        return None

    @staticmethod
    def _validate_play(arguments: Mapping[str, Any]) -> Optional[str]:
        if set(arguments) != {"search_handle", "result_id"}:
            return "unexpected_arguments"
        if not all(
            isinstance(arguments.get(name), str)
            and _HANDLE_RE.fullmatch(str(arguments.get(name)))
            for name in ("search_handle", "result_id")
        ):
            return "invalid_result_handle"
        return None

    @classmethod
    def _validate_search_and_play(
        cls, arguments: Mapping[str, Any]
    ) -> Optional[str]:
        if set(arguments) != {"query", "index"}:
            return "unexpected_arguments"
        index = arguments.get("index")
        if not cls._validate_query(arguments.get("query")):
            return "invalid_query"
        if isinstance(index, bool) or not isinstance(index, int) or not 1 <= index <= 5:
            return "index_out_of_range"
        return None

    @staticmethod
    def build_search_url(query: str) -> str:
        return _YOUTUBE_ORIGIN + "/results?" + urllib.parse.urlencode(
            {"search_query": query.strip()}
        )

    @staticmethod
    def _parse_exact_url(url: str) -> Optional[urllib.parse.SplitResult]:
        if not isinstance(url, str) or len(url) > 4_096:
            return None
        try:
            parsed = urllib.parse.urlsplit(url)
            _ = parsed.port
        except ValueError:
            return None
        if (
            parsed.scheme != "https"
            or parsed.netloc != "www.youtube.com"
            or parsed.hostname != "www.youtube.com"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port is not None
            or parsed.fragment
        ):
            return None
        return parsed

    @classmethod
    def _search_url_error(cls, url: str, expected_query: str) -> Optional[str]:
        parsed = cls._parse_exact_url(url)
        if parsed is None or parsed.path != "/results":
            return "unexpected_url"
        pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if len(pairs) != 1 or pairs[0][0] != "search_query":
            return "unexpected_url"
        if pairs[0][1] != expected_query:
            return "search_query_mismatch"
        return None

    @classmethod
    def canonicalize_watch_url(cls, href: str) -> Optional[tuple[str, str]]:
        if not isinstance(href, str) or not href or len(href) > 2_048:
            return None
        if href.startswith("/") and not href.startswith("//"):
            candidate = _YOUTUBE_ORIGIN + href
        else:
            candidate = href
        parsed = cls._parse_exact_url(candidate)
        if parsed is None or parsed.path != "/watch":
            return None
        values = [value for key, value in urllib.parse.parse_qsl(
            parsed.query, keep_blank_values=True
        ) if key == "v"]
        if len(values) != 1 or not _VIDEO_ID_RE.fullmatch(values[0]):
            return None
        video_id = values[0]
        return f"{_YOUTUBE_ORIGIN}/watch?v={video_id}", video_id

    def search(
        self,
        query: str,
        *,
        context: ExecutionContext,
        cancel_event: Optional[threading.Event] = None,
    ) -> ToolResult:
        query = query.strip() if isinstance(query, str) else query
        if not self._validate_query(query) or not self._valid_context(context):
            return ToolResult.rejected("搜索请求未通过本地校验。", error="invalid_query")
        if self.system != "Darwin":
            return ToolResult.rejected("当前平台不受支持。", error="unsupported_platform")
        if self._cancelled(cancel_event):
            return ToolResult.rejected("操作已取消。", error="cancelled")

        url = self.build_search_url(query)
        try:
            target = self._port.open_normal_tab(url)
        except BrowserPortError as exc:
            return self._port_failure(exc.code)
        except Exception:
            return self._port_failure("browser_automation_failed")

        state, error = self._wait_for_search(target, query, cancel_event)
        if error:
            return ToolResult(
                False,
                False,
                "未验证到预期的 YouTube 搜索页。",
                evidence=(
                    self._evidence("search_navigation", False, context.task_id),
                ),
                error=error,
            )
        now = self._now()
        handle = self._new_handle()
        snapshot = _SearchSnapshot(
            handle,
            context.task_id,
            context.turn_id,
            context.principal_id,
            context.authorization_token,
            query,
            target,
            url,
            now,
            min(now + self.search_ttl, context.authorization_expires_at),
        )
        with self._lock:
            self._searches[handle] = snapshot
        return ToolResult(
            True,
            True,
            "已导航到绑定的 YouTube 搜索地址。",
            observation={
                "search_handle": handle,
                "query": query,
                "expires_in_seconds": max(
                    0, round(snapshot.expires_at - now)
                ),
            },
            evidence=(
                self._evidence(
                    "search_navigation_verified",
                    True,
                    context.task_id,
                    query_sha256=hashlib.sha256(query.encode("utf-8")).hexdigest(),
                    ready_state=str(state.get("ready_state", "")),
                ),
            ),
        )

    def list_results(
        self,
        search_handle: str,
        *,
        context: ExecutionContext,
        limit: int = 5,
        cancel_event: Optional[threading.Event] = None,
    ) -> ToolResult:
        if (
            not isinstance(search_handle, str)
            or not _HANDLE_RE.fullmatch(search_handle)
            or not self._valid_context(context)
            or isinstance(limit, bool)
            or not isinstance(limit, int)
            or not 1 <= limit <= 5
        ):
            return ToolResult.rejected("搜索句柄无效。", error="invalid_search_handle")
        snapshot, error = self._get_search(search_handle, context)
        if error:
            return ToolResult.rejected("搜索句柄无效或已过期。", error=error)
        assert snapshot is not None
        if self._cancelled(cancel_event):
            return ToolResult.rejected("操作已取消。", error="cancelled")

        state, state_error = self._observe_search(snapshot)
        if state_error:
            return ToolResult.rejected("搜索页面已变化或关闭。", error=state_error)
        try:
            payload = self._port.extract_search_results(snapshot.target)
        except BrowserPortError as exc:
            return self._port_failure(exc.code)
        except Exception:
            return self._port_failure("browser_automation_failed")
        payload_error = self._validate_result_payload(payload, snapshot.query)
        if payload_error:
            return ToolResult.rejected("无法安全读取当前搜索结果。", error=payload_error)

        videos = self._extract_videos(payload.get("results"), limit)
        if not videos:
            return ToolResult.rejected(
                "没有读取到可验证的自然视频结果。",
                error="no_verified_video_results",
            )
        now = self._now()
        public_results: list[dict[str, str]] = []
        with self._lock:
            current = self._searches.get(search_handle)
            if current is not snapshot or current.consumed or now > current.expires_at:
                return ToolResult.rejected("搜索快照已失效。", error="stale_search_handle")
            for old_id in current.result_ids:
                self._results.pop(old_id, None)
            current.result_ids.clear()
            current.generation += 1
            for video in videos:
                result_id = self._new_handle_locked()
                expires_at = min(current.expires_at, now + self.result_ttl)
                self._results[result_id] = _ResultCapability(
                    result_id,
                    search_handle,
                    current.generation,
                    video,
                    expires_at,
                )
                current.result_ids.add(result_id)
                public_results.append(
                    {
                        "result_id": result_id,
                        "title": video.title,
                        "channel": video.channel,
                    }
                )
        return ToolResult(
            True,
            True,
            f"已读取 {len(public_results)} 个 YouTube 自然视频结果。",
            observation={"search_handle": search_handle, "results": public_results},
            evidence=(
                self._evidence(
                    "organic_results_verified",
                    True,
                    context.task_id,
                    count=len(public_results),
                    ready_state=str(state.get("ready_state", "")),
                ),
            ),
        )

    def play_result(
        self,
        search_handle: str,
        result_id: str,
        *,
        context: ExecutionContext,
        cancel_event: Optional[threading.Event] = None,
    ) -> ToolResult:
        snapshot, capability, error = self._reserve_result(
            search_handle, result_id, context
        )
        if error:
            return ToolResult.rejected("视频结果句柄无效或已过期。", error=error)
        assert snapshot is not None and capability is not None
        if self._cancelled(cancel_event):
            return ToolResult.rejected("操作已取消。", error="cancelled")
        _state, state_error = self._observe_search(snapshot)
        if state_error:
            return ToolResult.rejected("搜索页面已变化或关闭。", error=state_error)

        video = capability.video
        if self._cancelled(cancel_event):
            return ToolResult.rejected("操作已取消。", error="cancelled")
        try:
            self._port.navigate(snapshot.target, video.canonical_url)
        except BrowserPortError as exc:
            return self._port_failure(exc.code)
        except Exception:
            return self._port_failure("browser_automation_failed")
        navigation_error = self._wait_for_watch(
            snapshot.target, video.video_id, cancel_event
        )
        if navigation_error:
            return ToolResult.rejected("未验证到选中的视频页。", error=navigation_error)
        if self._cancelled(cancel_event):
            return ToolResult.rejected("操作已取消。", error="cancelled")
        try:
            self._port.request_play(snapshot.target, video.video_id)
        except BrowserPortError as exc:
            return self._port_failure(exc.code)
        except Exception:
            return self._port_failure("browser_automation_failed")

        verified, player_error, progress = self._wait_for_playback(
            snapshot.target, video.video_id, cancel_event
        )
        if not verified:
            if player_error == "ad_playing":
                message = "已打开选中的视频，但当前正在播放广告。"
            else:
                message = "已打开视频，但未验证到正常播放。"
            return ToolResult(
                False,
                False,
                message,
                observation={"title": video.title, "channel": video.channel},
                evidence=(
                    self._evidence("playback_verified", False, context.task_id),
                ),
                error=player_error,
            )
        playback_handle = self._new_handle()
        return ToolResult(
            True,
            True,
            f"正在播放：{video.title}",
            observation={
                "playback_handle": playback_handle,
                "title": video.title,
                "channel": video.channel,
                "state": "playing",
            },
            evidence=(
                self._evidence(
                    "playback_verified",
                    True,
                    context.task_id,
                    progress_seconds=round(progress, 3),
                ),
            ),
        )

    def search_and_play(
        self,
        query: str,
        index: int,
        *,
        context: ExecutionContext,
        cancel_event: Optional[threading.Event] = None,
    ) -> ToolResult:
        searched = self.search(query, context=context, cancel_event=cancel_event)
        if not searched.success:
            return searched
        handle = str(searched.observation["search_handle"])
        listed = self.list_results(
            handle,
            context=context,
            limit=5,
            cancel_event=cancel_event,
        )
        if not listed.success:
            return self._combine(searched, listed)
        results = listed.observation.get("results", [])
        if not isinstance(index, int) or isinstance(index, bool) or not 1 <= index <= len(results):
            unavailable = ToolResult.rejected(
                "搜索结果数量不足，无法选择指定项。",
                error="result_index_unavailable",
            )
            return self._combine(searched, listed, unavailable)
        result_id = str(results[index - 1]["result_id"])
        played = self.play_result(
            handle,
            result_id,
            context=context,
            cancel_event=cancel_event,
        )
        return self._combine(searched, listed, played)

    def _search_tool(
        self,
        arguments: Mapping[str, Any],
        context: ExecutionContext,
        cancel_event: Optional[threading.Event],
    ) -> ToolResult:
        return self.search(
            str(arguments["query"]),
            context=context,
            cancel_event=cancel_event,
        )

    def _list_tool(
        self,
        arguments: Mapping[str, Any],
        context: ExecutionContext,
        cancel_event: Optional[threading.Event],
    ) -> ToolResult:
        return self.list_results(
            str(arguments["search_handle"]),
            context=context,
            limit=int(arguments.get("limit", 5)),
            cancel_event=cancel_event,
        )

    def _play_tool(
        self,
        arguments: Mapping[str, Any],
        context: ExecutionContext,
        cancel_event: Optional[threading.Event],
    ) -> ToolResult:
        return self.play_result(
            str(arguments["search_handle"]),
            str(arguments["result_id"]),
            context=context,
            cancel_event=cancel_event,
        )

    def _search_and_play_tool(
        self,
        arguments: Mapping[str, Any],
        context: ExecutionContext,
        cancel_event: Optional[threading.Event],
    ) -> ToolResult:
        return self.search_and_play(
            str(arguments["query"]),
            int(arguments["index"]),
            context=context,
            cancel_event=cancel_event,
        )

    def _wait_for_search(
        self,
        target: Any,
        query: str,
        cancel_event: Optional[threading.Event],
    ) -> tuple[Mapping[str, Any], Optional[str]]:
        deadline = self._now() + self.timeout
        last_state: Mapping[str, Any] = {}
        while self._now() <= deadline:
            if self._cancelled(cancel_event):
                return last_state, "cancelled"
            try:
                state = self._port.observe_tab(target)
            except BrowserPortError as exc:
                return last_state, exc.code
            except Exception:
                return last_state, "browser_automation_failed"
            last_state = state
            if state.get("exists") is not True:
                return state, "target_closed"
            if state.get("mode") != "normal":
                return state, "unexpected_target"
            error = self._search_url_error(str(state.get("url", "")), query)
            if error:
                return state, error
            if not state.get("loading", False) and state.get("ready_state") in {
                "interactive",
                "complete",
            }:
                return state, None
            self._sleep(0.1)
        return last_state, "navigation_timeout"

    def _observe_search(
        self, snapshot: _SearchSnapshot
    ) -> tuple[Mapping[str, Any], Optional[str]]:
        try:
            state = self._port.observe_tab(snapshot.target)
        except BrowserPortError as exc:
            return {}, exc.code
        except Exception:
            return {}, "browser_automation_failed"
        if state.get("exists") is not True:
            return state, "target_closed"
        error = self._search_url_error(str(state.get("url", "")), snapshot.query)
        if error:
            return state, "search_page_changed"
        if state.get("mode") != "normal":
            return state, "unexpected_target"
        return state, None

    def _validate_result_payload(
        self, payload: Mapping[str, Any], query: str
    ) -> Optional[str]:
        if not isinstance(payload, Mapping) or payload.get("schema") != 1:
            return "dom_schema_unsupported"
        if payload.get("status") == "unsupported":
            return "dom_schema_unsupported"
        if payload.get("status") != "ready" or payload.get("ready_state") != "complete":
            return "dom_not_ready"
        url_error = self._search_url_error(str(payload.get("href", "")), query)
        if url_error:
            return "search_page_changed"
        if not isinstance(payload.get("results"), list) or len(payload["results"]) > 20:
            return "invalid_browser_payload"
        return None

    def _extract_videos(self, raw_results: Any, limit: int) -> tuple[_PrivateVideo, ...]:
        videos: list[_PrivateVideo] = []
        seen: set[str] = set()
        if not isinstance(raw_results, list):
            return ()
        for item in raw_results:
            if not isinstance(item, Mapping) or item.get("is_ad") is not False:
                continue
            title = self._clean_display_text(item.get("title"), 200)
            channel = self._clean_display_text(item.get("channel"), 100)
            canonical = self.canonicalize_watch_url(str(item.get("href") or ""))
            if not title or canonical is None or canonical[1] in seen:
                continue
            seen.add(canonical[1])
            videos.append(_PrivateVideo(title, channel, canonical[0], canonical[1]))
            if len(videos) >= limit:
                break
        return tuple(videos)

    def _reserve_result(
        self,
        search_handle: str,
        result_id: str,
        context: ExecutionContext,
    ) -> tuple[Optional[_SearchSnapshot], Optional[_ResultCapability], Optional[str]]:
        if not all(
            isinstance(value, str) and _HANDLE_RE.fullmatch(value)
            for value in (search_handle, result_id)
        ) or not self._valid_context(context):
            return None, None, "stale_result"
        now = self._now()
        with self._lock:
            snapshot = self._searches.get(search_handle)
            capability = self._results.get(result_id)
            if capability is None:
                return None, None, "stale_result"
            if snapshot is None or snapshot.consumed or now > snapshot.expires_at:
                return None, None, "stale_search_handle"
            if not self._scope_matches(snapshot, context):
                return None, None, "search_handle_scope_mismatch"
            if capability.search_handle != search_handle:
                return None, None, "result_handle_mismatch"
            if now > capability.expires_at or capability.generation != snapshot.generation:
                self._results.pop(result_id, None)
                return None, None, "stale_result"
            # Consume the entire snapshot before the first browser side effect.
            snapshot.consumed = True
            for stored_id in tuple(snapshot.result_ids):
                self._results.pop(stored_id, None)
            snapshot.result_ids.clear()
            return snapshot, capability, None

    def _wait_for_watch(
        self,
        target: Any,
        expected_video_id: str,
        cancel_event: Optional[threading.Event],
    ) -> Optional[str]:
        deadline = self._now() + self.timeout
        while self._now() <= deadline:
            if self._cancelled(cancel_event):
                return "cancelled"
            try:
                state = self._port.observe_tab(target)
            except BrowserPortError as exc:
                return exc.code
            except Exception:
                return "browser_automation_failed"
            if state.get("exists") is not True:
                return "target_closed"
            canonical = self.canonicalize_watch_url(str(state.get("url", "")))
            if canonical is not None and canonical[1] == expected_video_id:
                if not state.get("loading", False):
                    return None
            elif not state.get("loading", False):
                return "unexpected_url"
            self._sleep(0.1)
        return "navigation_timeout"

    def _wait_for_playback(
        self,
        target: Any,
        expected_video_id: str,
        cancel_event: Optional[threading.Event],
    ) -> tuple[bool, str, float]:
        deadline = self._now() + self.timeout
        previous_time: Optional[float] = None
        saw_ad = False
        while self._now() <= deadline:
            if self._cancelled(cancel_event):
                return False, "cancelled", 0.0
            try:
                sample = self._port.observe_player(target)
            except BrowserPortError as exc:
                return False, exc.code, 0.0
            except Exception:
                return False, "browser_automation_failed", 0.0
            if sample.get("ad_showing") is True:
                saw_ad = True
            elif self._valid_player_sample(sample, expected_video_id):
                current_time = float(sample["current_time"])
                if previous_time is not None and current_time > previous_time + 0.05:
                    return True, "", current_time - previous_time
                previous_time = current_time
            self._sleep(_PLAYER_SAMPLE_INTERVAL)
        return False, "ad_playing" if saw_ad else "playback_not_verified", 0.0

    def _valid_player_sample(
        self, sample: Mapping[str, Any], expected_video_id: str
    ) -> bool:
        if not isinstance(sample, Mapping) or sample.get("schema") != 1:
            return False
        canonical = self.canonicalize_watch_url(str(sample.get("url", "")))
        current_time = sample.get("current_time")
        ready_state = sample.get("ready_state")
        return (
            canonical is not None
            and canonical[1] == expected_video_id
            and sample.get("content_video_id") == expected_video_id
            and sample.get("player_found") is True
            and sample.get("video_found") is True
            and sample.get("ad_showing") is False
            and sample.get("paused") is False
            and sample.get("ended") is False
            and sample.get("unavailable") is False
            and sample.get("media_error") in {None, ""}
            and isinstance(ready_state, int)
            and not isinstance(ready_state, bool)
            and ready_state >= 2
            and isinstance(current_time, (int, float))
            and not isinstance(current_time, bool)
            and math.isfinite(float(current_time))
            and float(current_time) >= 0.0
        )

    def _get_search(
        self, handle: str, context: ExecutionContext
    ) -> tuple[Optional[_SearchSnapshot], Optional[str]]:
        now = self._now()
        with self._lock:
            snapshot = self._searches.get(handle)
            if snapshot is None or snapshot.consumed or now > snapshot.expires_at:
                return None, "stale_search_handle"
            if not self._scope_matches(snapshot, context):
                return None, "search_handle_scope_mismatch"
            return snapshot, None

    def _new_handle(self) -> str:
        with self._lock:
            return self._new_handle_locked()

    def _new_handle_locked(self) -> str:
        for _ in range(8):
            token = self._token_factory()
            if (
                isinstance(token, str)
                and _HANDLE_RE.fullmatch(token)
                and token not in self._searches
                and token not in self._results
            ):
                return token
        raise RuntimeError("token_factory_failed")

    def _valid_context(self, context: Any) -> bool:
        if not isinstance(context, ExecutionContext):
            return False
        if not all(
            isinstance(value, str)
            and 1 <= len(value) <= 200
            and _CONTROL_RE.search(value) is None
            for value in (
                context.task_id,
                context.turn_id,
                context.principal_id,
                context.authorization_token,
            )
        ):
            return False
        expires_at = context.authorization_expires_at
        return (
            isinstance(expires_at, (int, float))
            and not isinstance(expires_at, bool)
            and math.isfinite(float(expires_at))
            and self._now() <= float(expires_at)
        )

    @staticmethod
    def _scope_matches(
        snapshot: _SearchSnapshot, context: ExecutionContext
    ) -> bool:
        return (
            snapshot.task_id == context.task_id
            and snapshot.turn_id == context.turn_id
            and snapshot.principal_id == context.principal_id
            and snapshot.authorization_token == context.authorization_token
        )

    @staticmethod
    def _clean_display_text(value: Any, limit: int) -> str:
        if not isinstance(value, str):
            return ""
        return re.sub(r"\s+", " ", value).strip()[:limit]

    @staticmethod
    def _cancelled(cancel_event: Optional[threading.Event]) -> bool:
        return cancel_event is not None and cancel_event.is_set()

    @staticmethod
    def _evidence(kind: str, ok: bool, task_id: str, **extra: Any) -> Mapping[str, Any]:
        return {"kind": kind, "ok": ok, "task_id": task_id, **extra}

    @staticmethod
    def _port_failure(error: str) -> ToolResult:
        messages = {
            "permission_denied": "Chrome 自动化权限未授予。",
            "js_automation_disabled": "Chrome 尚未允许来自 Apple Events 的 JavaScript。",
            "target_closed": "绑定的 Chrome 标签页已关闭。",
        }
        return ToolResult.rejected(
            messages.get(error, "Chrome 受限自动化失败。"),
            error=error,
        )

    @staticmethod
    def _combine(*results: ToolResult) -> ToolResult:
        final = results[-1]
        evidence: list[Mapping[str, Any]] = []
        for result in results:
            evidence.extend(result.evidence)
        return ToolResult(
            final.success,
            final.verified,
            final.message,
            observation=final.observation,
            evidence=tuple(evidence),
            error=final.error,
        )


def build_action_kernel(
    *, youtube_adapter: Optional[YouTubeAdapter] = None
) -> ActionKernel:
    kernel = ActionKernel()
    (youtube_adapter or YouTubeAdapter()).register(kernel)
    return kernel
