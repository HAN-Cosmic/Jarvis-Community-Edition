"""Deterministic, confirmation-gated low-risk macOS actions."""

from __future__ import annotations

import json
import platform
import re
import secrets
import subprocess
import threading
import time
import urllib.parse
from dataclasses import dataclass
from typing import Any, Mapping, Optional

from action_kernel import (
    ActionAuthorization,
    ActionKernel,
    ConfirmationGrant,
    ExecutionContext,
    RiskLevel,
    ToolCall,
    ToolDefinition,
    ToolResult,
)
from action_contracts import ActionPlan, ExecutionResult, VerifiedCommand
from macos_accessibility import AccessibilityPortError, register_accessibility_tools
from macos_apps import ApplicationPortError, register_application_tools
from netease_adapter import register_netease_tools
from youtube_adapter import build_action_kernel


@dataclass(frozen=True)
class ActionProposal:
    action_id: str
    title: str
    detail: str
    command: tuple[str, ...]
    requires_confirmation: bool = True
    tool_call: Optional[ToolCall] = None


@dataclass(frozen=True)
class PreparedAction:
    """One proposal bound to an opaque local capability before HUD approval."""

    proposal: ActionProposal
    tool_call: ToolCall
    requires_confirmation: bool


@dataclass(frozen=True)
class _BoundLegacyAction:
    proposal: ActionProposal
    task_id: str
    turn_id: str
    principal_id: str
    authorization_token: str
    target_snapshot: Mapping[str, Any]


class ActionPreparationError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


_APPS = {
    # macOS and Apple productivity apps installed on this machine.
    "访达": "Finder",
    "finder": "Finder",
    "safari": "Safari",
    "浏览器": "Google Chrome",
    "日历": "Calendar",
    "备忘录": "Notes",
    "提醒事项": "Reminders",
    "计算器": "Calculator",
    "地图": "Maps",
    "照片": "Photos",
    "邮件": "Mail",
    "通讯录": "Contacts",
    "通讯录app": "Contacts",
    "预览": "Preview",
    "快捷指令": "Shortcuts",
    "文本编辑": "TextEdit",
    "textedit": "TextEdit",
    "notes": "Notes",
    "语音备忘录": "VoiceMemos",
    "facetime": "FaceTime",
    "keynote": "Keynote Creator Studio",
    "numbers": "Numbers Creator Studio",
    "pages": "Pages Creator Studio",
    "系统设置": "System Settings",

    # Browsers and communication apps.
    "网易云音乐": "网易云音乐",
    "网易云": "网易云音乐",
    "neteasemusic": "网易云音乐",
    "neteasecloudmusic": "网易云音乐",
    "谷歌浏览器": "Google Chrome",
    "googlechrome": "Google Chrome",
    "chrome": "Google Chrome",
    "火狐": "Firefox",
    "火狐浏览器": "Firefox",
    "firefox": "Firefox",
    "微信": "微信",
    "wechat": "微信",
    "qq": "QQ",
    "飞书": "Lark",
    "lark": "Lark",

    # Installed creation, development, and knowledge tools.
    "chatgpt": "ChatGPT",
    "codex": "Codex Dream Skin",
    "notion": "Notion",
    "obsidian": "Obsidian",
    "canva": "Canva",
    "wps": "WPS Office",
    "wpsoffice": "WPS Office",
    "xcode": "Xcode",
    "githubdesktop": "GitHub Desktop",
    "github桌面版": "GitHub Desktop",
    "docker": "Docker",
    "raycast": "Raycast",
    "photoshop": "Adobe Photoshop 2026",
    "ps": "Adobe Photoshop 2026",
    "premiere": "Adobe Premiere Pro 2025",
    "premierepro": "Adobe Premiere Pro 2025",
    "pr": "Adobe Premiere Pro 2025",
    "达芬奇": "DaVinci Resolve",
    "davinci": "DaVinci Resolve",
    "davinciresolve": "DaVinci Resolve",
    "剪映": "VideoFusion-macOS",
    "videofusion": "VideoFusion-macOS",

    # Installed media and consumer apps.
    "qq音乐": "QQMusic",
    "steam": "Steam",
    "豆包": "豆包",
    "全民k歌": "全民K歌",
    "夸克网盘": "QuarkCloudDrive",
    "夸克云盘": "QuarkCloudDrive",
    "easydict": "Easydict",
}

_SITES = {
    "b站": ("B 站", "https://www.bilibili.com/"),
    "哔哩哔哩": ("B 站", "https://www.bilibili.com/"),
    "bilibili": ("B 站", "https://www.bilibili.com/"),
    "知乎": ("知乎", "https://www.zhihu.com/"),
    "youtube": ("YouTube", "https://www.youtube.com/"),
    "油管": ("YouTube", "https://www.youtube.com/"),
}

_SITE_ACTIONS = {
    f"browser:site:{site_name.lower()}": site_url
    for site_name, site_url in set(_SITES.values())
}
_ALLOWED_APP_NAMES = frozenset(_APPS.values())

_CHROME_ALIASES = r"(?:谷歌浏览器|googlechrome|chrome)"
_POLITE_PREFIX = r"(?:请)?(?:帮我)?"

_YOUTUBE_PREFIX = re.compile(
    r"^(?:请)?(?:帮我)?"
    r"(?:(?:用|在)?(?:谷歌浏览器|google\s*chrome|chrome)(?:里|中)?"
    r"(?:打开|进入)?(?:然后)?(?:打开|进入)?|(?:打开|进入|在)?)"
    r"(?:youtube|油管)(?:上|里|中|上面)?(?:然后)?$",
    flags=re.IGNORECASE,
)
_YOUTUBE_SELECTION = re.compile(
    r"^(?P<query>.+?)(?:(?:，|,)?(?:然后|并且|并)?\s*"
    r"(?:点击|打开|播放)\s*(?:搜索结果(?:中|里|里的)?)?\s*"
    r"第?\s*(?P<index>[一二三四五1-5])\s*(?:个|条)?\s*"
    r"(?:视频|结果)?)$",
    flags=re.IGNORECASE | re.DOTALL,
)
_CHINESE_INDEXES = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5}
_NETEASE_CONTEXT_TTL_SECONDS = 45.0


def _parse_netease_tool_call(
    text: str, *, allow_contextual_followup: bool = False
) -> Optional[ToolCall]:
    """Parse an explicit artist/song request without treating payload as code."""
    candidate = text.strip().rstrip("。！？!?")
    explicit = re.fullmatch(
        r"(?:请)?(?:帮我)?(?:"
        r"(?:(?:打开|启动|开启)?(?:网易云音乐|网易云)(?:里|里面|中|上)?"
        r"(?:[,，]?\s*(?:然后|并且|并))?)"
        r"|(?:(?:用|在)(?:网易云音乐|网易云)(?:里|里面|中|上)?))"
        r"[,，]?\s*(?P<verb>搜索|搜一下|搜|播放)(?P<payload>.+)",
        candidate,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if explicit is not None:
        matched = explicit
    elif allow_contextual_followup:
        matched = re.fullmatch(
            r"(?:请)?(?:帮我)?(?P<verb>搜索|搜一下|搜|播放)(?P<payload>.+)",
            candidate,
            flags=re.IGNORECASE | re.DOTALL,
        )
        if matched is None:
            return None
    else:
        return None
    payload = matched.group("payload").strip()

    # "播放 歌手的歌名" asks for the same search-then-play as "搜索 … 并播放".
    play = matched.group("verb") == "播放" or re.search(
        r"(?:[,，]?\s*(?:然后|并且|并)?\s*播放)\s*$", payload
    ) is not None
    payload = re.sub(
        r"(?:[,，]?\s*(?:然后|并且|并)?\s*播放)\s*$", "", payload
    ).strip()
    payload = re.sub(r"^(?:歌手)?", "", payload).strip()
    match = re.fullmatch(
        r"(?P<artist>[^，,《》「」]{1,80}?)(?:的歌曲|的歌|的|\s+|[《「])"
        r"(?P<song>[^》」，,]{1,120})(?:[》」])?",
        payload,
        flags=re.DOTALL,
    )
    if match is None:
        return None
    artist = match.group("artist").strip(" 《「")
    song = match.group("song").strip(" 》」")
    if not artist or not song or _CONTROL_TEXT_RE.search(artist + song):
        return None
    tool = "netease.search_and_play" if play else "netease.search"
    return ToolCall(tool, {"artist": artist, "song": song})


def _valid_youtube_prefix(prefix: str) -> bool:
    normalized = re.sub(r"[\s，,]+", "", prefix).lower()
    return re.fullmatch(
        r"(?:请)?(?:帮我)?(?:"
        r"(?:(?:用|在|打开|启动|开启)?"
        r"(?:谷歌浏览器|googlechrome|chrome)(?:里|中)?"
        r"(?:然后|并且|并)?(?:在|打开|进入)?)"
        r"|(?:在|打开|进入)?"
        r")(?:youtube|油管)",
        normalized,
        flags=re.IGNORECASE,
    ) is not None


def _parse_youtube_tool_call(text: str) -> Optional[ToolCall]:
    """Parse only bounded YouTube search workflows while preserving query text."""
    candidate = text.strip().rstrip("。！？!?")
    alias = re.search(r"(?:youtube|油管)", candidate, flags=re.IGNORECASE)
    if alias is None:
        return None
    prefix = candidate[: alias.end()]
    remainder = candidate[alias.end() :].lstrip()
    suffix_match = re.match(r"^(?:上|里|中|上面)?(?:然后)?\s*(?:搜索|搜一下|搜)\s*(.+)$", remainder, flags=re.IGNORECASE | re.DOTALL)
    if not _valid_youtube_prefix(prefix) or suffix_match is None:
        return None
    payload = suffix_match.group(1).strip()
    selection = _YOUTUBE_SELECTION.fullmatch(payload)
    if selection is None:
        query = payload
        if 1 <= len(query) <= 120:
            return ToolCall("youtube.search", {"query": query})
        return None
    query = selection.group("query").strip()
    raw_index = selection.group("index")
    index = _CHINESE_INDEXES.get(raw_index, int(raw_index) if raw_index.isdigit() else 0)
    if not 1 <= len(query) <= 120 or not 1 <= index <= 5:
        return None
    return ToolCall("youtube.search_and_play", {"query": query, "index": index})

_CHROME_NEW_TAB_SCRIPT = """tell application "Google Chrome"
activate
if (count windows) = 0 then make new window
tell front window to make new tab at after active tab
end tell"""

_CHROME_CLOSE_TAB_SCRIPT = """tell application "Google Chrome"
if (count windows) = 0 then error "No Chrome window"
close active tab of front window
end tell"""

_CHROME_NEXT_TAB_SCRIPT = """tell application "Google Chrome"
if (count windows) = 0 then error "No Chrome window"
tell front window
set tabCount to count tabs
if tabCount > 1 then set active tab index to (active tab index mod tabCount) + 1
end tell
activate
end tell"""

_CHROME_PREVIOUS_TAB_SCRIPT = """tell application "Google Chrome"
if (count windows) = 0 then error "No Chrome window"
tell front window
set tabCount to count tabs
if tabCount > 1 then
set currentIndex to active tab index
if currentIndex = 1 then
set active tab index to tabCount
else
set active tab index to currentIndex - 1
end if
end if
end tell
activate
end tell"""

_CHROME_TAB_COMMANDS = {
    "browser:tab:new": (
        {"新建标签页", "打开新标签页", "新建一个标签页", "新标签页"},
        "新建标签页",
        _CHROME_NEW_TAB_SCRIPT,
        False,
    ),
    "browser:tab:close": (
        {"关闭标签页", "关闭当前标签页", "关掉当前标签页"},
        "关闭当前标签页",
        _CHROME_CLOSE_TAB_SCRIPT,
        True,
    ),
    "browser:tab:next": (
        {"下一个标签页", "切换到下一个标签页", "下一个页签"},
        "切换到下一个标签页",
        _CHROME_NEXT_TAB_SCRIPT,
        False,
    ),
    "browser:tab:previous": (
        {"上一个标签页", "切换到上一个标签页", "上一个页签"},
        "切换到上一个标签页",
        _CHROME_PREVIOUS_TAB_SCRIPT,
        False,
    ),
}

_CHROME_TAB_STATE_SCRIPT = """
if application id "com.google.Chrome" is not running then error "Chrome is not running"
tell application id "com.google.Chrome"
    if (count windows) is 0 then error "Chrome has no window"
    set targetWindow to front window
    set targetTab to active tab of targetWindow
    return (id of targetWindow as text) & linefeed & (id of targetTab as text) & linefeed & (URL of targetTab as text)
end tell
"""

_CHROME_BOUND_BACK_SCRIPT = """
on run argv
    if application id "com.google.Chrome" is not running then error "STALE_TARGET"
    tell application id "com.google.Chrome"
        if (count windows) is 0 then error "STALE_TARGET"
        set targetWindow to front window
        set targetTab to active tab of targetWindow
        if (id of targetWindow as text) is not item 1 of argv then error "STALE_TARGET"
        if (id of targetTab as text) is not item 2 of argv then error "STALE_TARGET"
        if (URL of targetTab as text) is not item 3 of argv then error "STALE_TARGET"
        go back targetTab
    end tell
end run
"""


_CHROME_NAVIGATION_COMMANDS = {
    "browser:reload": ({"刷新", "刷新页面", "重新加载", "重新加载页面"}, "刷新当前页面", "reload"),
    "browser:back": ({"后退", "返回", "返回上一页", "回到上一页"}, "返回上一页", "go back"),
    "browser:forward": ({"前进", "前往下一页", "回到下一页"}, "前往下一页", "go forward"),
}

_CHROME_FIND_SCRIPT = """on run argv
set needleLiteral to item 1 of argv
tell application "Google Chrome"
if (count windows) = 0 then error "No Chrome window"
execute active tab of front window javascript ("window.find(" & needleLiteral & ", false, false, true, false, false, false)")
activate
end tell
end run"""

_FRONT_WINDOW_SCRIPTS = {
    "window:minimize": (
        {"最小化当前窗口", "最小化这个窗口", "最小化窗口"},
        "最小化当前窗口",
        'set value of attribute "AXMinimized" of window 1 to true',
        False,
    ),
    "window:restore": (
        {"恢复当前窗口", "恢复窗口", "还原窗口"},
        "恢复当前窗口",
        'set value of attribute "AXMinimized" of window 1 to false',
        False,
    ),
    "window:fullscreen": (
        {"全屏", "进入全屏", "全屏显示"},
        "将当前窗口设为全屏",
        'set value of attribute "AXFullScreen" of window 1 to true',
        False,
    ),
    "window:exit-fullscreen": (
        {"退出全屏", "取消全屏"},
        "退出当前窗口全屏",
        'set value of attribute "AXFullScreen" of window 1 to false',
        False,
    ),
    "window:close": (
        {"关闭当前窗口", "关掉当前窗口", "关闭这个窗口"},
        "关闭当前窗口",
        'perform action "AXClose" of window 1',
        True,
    ),
}

_SAFE_TEXT_TARGETS = {
    "备忘录": "com.apple.Notes",
    "notes": "com.apple.Notes",
    "文本编辑": "com.apple.TextEdit",
    "本编辑": "com.apple.TextEdit",
    "编辑": "com.apple.TextEdit",
    "textedit": "com.apple.TextEdit",
}

_WINDOW_TARGETS = {
    "浏览器": ("Google Chrome", "com.google.Chrome"),
    "谷歌浏览器": ("Google Chrome", "com.google.Chrome"),
    "为浏览器": ("Google Chrome", "com.google.Chrome"),
    "玩浏览器": ("Google Chrome", "com.google.Chrome"),
    "googlechrome": ("Google Chrome", "com.google.Chrome"),
    "chrome": ("Google Chrome", "com.google.Chrome"),
    "safari": ("Safari", "com.apple.Safari"),
}

_ALLOWED_WINDOW_BUNDLES = frozenset(
    bundle_id for _app_name, bundle_id in _WINDOW_TARGETS.values()
)

_TARGET_WINDOW_SCRIPT = """on run argv
set expectedBundle to item 1 of argv
set requestedAction to item 2 of argv
tell application "System Events"
set targetProcesses to every application process whose bundle identifier is expectedBundle
if (count targetProcesses) = 0 then error "Target application is not running"
set targetProcess to item 1 of targetProcesses
set frontmost of targetProcess to true
delay 0.2
tell targetProcess
if (count windows) = 0 then error "No target window"
if requestedAction is "minimize" then
set value of attribute "AXMinimized" of window 1 to true
else if requestedAction is "restore" then
set value of attribute "AXMinimized" of window 1 to false
else if requestedAction is "fullscreen" then
set value of attribute "AXFullScreen" of window 1 to true
else if requestedAction is "exit-fullscreen" then
set value of attribute "AXFullScreen" of window 1 to false
else
error "Unsupported window action"
end if
end tell
end tell
end run"""

_SAFE_TEXT_INPUT_SCRIPT = """on run argv
set expectedBundle to item 1 of argv
set inputText to item 2 of argv
tell application "System Events"
set targetProcesses to every application process whose bundle identifier is expectedBundle
if (count targetProcesses) = 0 then error "Target application is not running"
set targetProcess to item 1 of targetProcesses
set frontmost of targetProcess to true
delay 0.2
set focusedElement to value of attribute "AXFocusedUIElement" of targetProcess
set focusedRole to value of attribute "AXRole" of focusedElement
if focusedRole is not in {"AXTextArea", "AXTextField", "AXComboBox"} then error "Focused control is not editable"
tell targetProcess to keystroke inputText
end tell
end run"""

_NOTES_APPEND_SCRIPT = """on run argv
set inputText to item 1 of argv
set escapedText to my escapeHTML(inputText)
tell application "Notes"
set selectedNotes to selection
if (count selectedNotes) is not 1 then error "Exactly one note must be selected"
set targetNote to item 1 of selectedNotes
set existingBody to body of targetNote
if existingBody is "" then
set body of targetNote to escapedText
else
set body of targetNote to existingBody & "<div><br></div><div>" & escapedText & "</div>"
end if
show targetNote
activate
end tell
end run

on escapeHTML(sourceText)
set resultText to sourceText
set resultText to my replaceText("&", "&amp;", resultText)
set resultText to my replaceText("<", "&lt;", resultText)
set resultText to my replaceText(">", "&gt;", resultText)
set resultText to my replaceText(quote, "&quot;", resultText)
set resultText to my replaceText(return, "<br>", resultText)
set resultText to my replaceText(linefeed, "<br>", resultText)
return resultText
end escapeHTML

on replaceText(findText, replacementText, sourceText)
set previousDelimiters to AppleScript's text item delimiters
set AppleScript's text item delimiters to findText
set textParts to text items of sourceText
set AppleScript's text item delimiters to replacementText
set resultText to textParts as text
set AppleScript's text item delimiters to previousDelimiters
return resultText
end replaceText"""

_SAFE_CANCEL_SCRIPT = """tell application "System Events"
set frontProcess to first application process whose frontmost is true
tell frontProcess
if (count windows) = 0 then error "No front window"
set cancelButtons to every button of window 1 whose name is in {"取消", "Cancel"}
if (count cancelButtons) = 0 then error "No cancel button"
click item 1 of cancelButtons
end tell
end tell"""

_MUSIC_CONTROL_SCRIPT = """on run argv
if application id "com.apple.Music" is not running then return "unavailable"
tell application id "com.apple.Music"
if item 1 of argv is "play" then
    play
else if item 1 of argv is "pause" then
    pause
else
    return "invalid"
end if
repeat 15 times
    if item 1 of argv is "play" and player state is playing then return "playing"
    if item 1 of argv is "pause" and player state is paused then return "paused"
    delay 0.05
end repeat
return "unverified"
end tell
end run"""


def _music_action(action_id: str) -> ActionProposal:
    operation = {"media:play": "play", "media:pause": "pause"}[action_id]
    return ActionProposal(
        action_id, "音乐", "继续播放音乐" if operation == "play" else "暂停音乐",
        ("osascript", "-e", _MUSIC_CONTROL_SCRIPT, operation), False,
    )


_APP_RUNNING_STATE_SCRIPT = """on run argv
set expectedName to item 1 of argv
set expectedState to item 2 of argv
tell application "System Events"
set matches to every application process whose name is expectedName
if expectedState is "stopped" then return (count matches) is 0
if (count matches) is not 1 then return false
return frontmost of item 1 of matches
end tell
end run"""

_CHROME_HAS_URL_SCRIPT = """on run argv
set expectedUrl to item 1 of argv
tell application id "com.google.Chrome"
repeat with targetWindow in windows
repeat with targetTab in tabs of targetWindow
if (URL of targetTab) is expectedUrl then return true
end repeat
end repeat
return false
end tell
end run"""

_TARGET_WINDOW_STATE_SCRIPT = """on run argv
set expectedBundle to item 1 of argv
set requestedState to item 2 of argv
tell application "System Events"
set targetProcesses to every application process whose bundle identifier is expectedBundle
if (count targetProcesses) is not 1 then return false
set targetProcess to item 1 of targetProcesses
tell targetProcess
if (count windows) = 0 then return false
if requestedState is "minimize" then
return value of attribute "AXMinimized" of window 1
else if requestedState is "restore" then
return not (value of attribute "AXMinimized" of window 1)
else if requestedState is "fullscreen" then
return value of attribute "AXFullScreen" of window 1
else if requestedState is "exit-fullscreen" then
return not (value of attribute "AXFullScreen" of window 1)
end if
end tell
end tell
return false
end run"""

_NOTES_SELECTED_ID_SCRIPT = """tell application "Notes"
set selectedNotes to selection
if (count selectedNotes) is not 1 then error "Exactly one note must be selected"
return id of item 1 of selectedNotes
end tell"""

_NOTES_BOUND_APPEND_SCRIPT = """on run argv
set expectedNoteId to item 1 of argv
set inputText to item 2 of argv
set escapedText to my escapeHTML(inputText)
tell application "Notes"
set selectedNotes to selection
if (count selectedNotes) is not 1 then error "Exactly one note must be selected"
set targetNote to item 1 of selectedNotes
if (id of targetNote) is not expectedNoteId then error "STALE_TARGET"
set existingBody to body of targetNote
if existingBody is "" then
set body of targetNote to escapedText
else
set body of targetNote to existingBody & "<div><br></div><div>" & escapedText & "</div>"
end if
set verifiedBody to body of targetNote
if verifiedBody does not contain escapedText then error "POSTCONDITION_FAILED"
show targetNote
activate
return id of targetNote
end tell
end run

on escapeHTML(sourceText)
set resultText to sourceText
set resultText to my replaceText("&", "&amp;", resultText)
set resultText to my replaceText("<", "&lt;", resultText)
set resultText to my replaceText(">", "&gt;", resultText)
set resultText to my replaceText(quote, "&quot;", resultText)
set resultText to my replaceText(return, "<br>", resultText)
set resultText to my replaceText(linefeed, "<br>", resultText)
return resultText
end escapeHTML

on replaceText(findText, replacementText, sourceText)
set previousDelimiters to AppleScript's text item delimiters
set AppleScript's text item delimiters to findText
set textParts to text items of sourceText
set AppleScript's text item delimiters to replacementText
set resultText to textParts as text
set AppleScript's text item delimiters to previousDelimiters
return resultText
end replaceText"""

_VOLUME_STATE_SCRIPT = """set currentSettings to get volume settings
return (output volume of currentSettings as text) & linefeed & (output muted of currentSettings as text)"""

_BOUND_HANDLE_RE = re.compile(r"^[A-Za-z0-9_-]{24,160}$")
_CONTROL_TEXT_RE = re.compile(r"[\x00-\x1f\x7f]")
_LOCAL_EXECUTABLES = {
    "open": "/usr/bin/open",
    "osascript": "/usr/bin/osascript",
}

_LIFECYCLE_APP_IDS = {
    "Notes": "notes",
    "TextEdit": "textedit",
    "Google Chrome": "chrome",
    "网易云音乐": "netease_music",
}


class ComputerActionService:
    """Parse only exact allowlisted intents and execute without a shell."""

    def __init__(
        self,
        system: Optional[str] = None,
        action_kernel: Optional[ActionKernel] = None,
    ):
        self.system = system or platform.system()
        self._pending_text: Optional[str] = None
        self.action_kernel = action_kernel or build_action_kernel()
        self.last_execution_result: Optional[ToolResult] = None
        self.last_plan_result: Optional[ExecutionResult] = None
        self._bound_actions: dict[str, _BoundLegacyAction] = {}
        self._bound_lock = threading.RLock()
        self._context_lock = threading.RLock()
        self._active_app_context: Optional[tuple[str, float]] = None
        self.applications = register_application_tools(self.action_kernel)
        self.accessibility = register_accessibility_tools(self.action_kernel)
        self.netease = register_netease_tools(self.action_kernel)
        self.action_kernel.register(
            ToolDefinition(
                "local.reversible_action",
                RiskLevel.REVERSIBLE,
                self._execute_reversible_bound_action,
                self._validate_bound_action,
                "Execute one pre-bound reversible local action",
            )
        )
        self.action_kernel.register(
            ToolDefinition(
                "local.confirmed_action",
                RiskLevel.CONFIRMATION_REQUIRED,
                self._execute_confirmed_bound_action,
                self._validate_bound_action,
                "Execute one pre-bound local action after physical confirmation",
            )
        )

    @staticmethod
    def _text_input_proposal(bundle_id: str, input_text: str) -> ActionProposal:
        if bundle_id == "com.apple.Notes":
            detail = f"向当前选中的备忘录末尾追加“{input_text}”"
            command = ("osascript", "-e", _NOTES_APPEND_SCRIPT, input_text)
        else:
            detail = f"在文本编辑的当前编辑位置输入“{input_text}”"
            command = (
                "osascript",
                "-e",
                _SAFE_TEXT_INPUT_SCRIPT,
                bundle_id,
                input_text,
            )
        return ActionProposal(
            f"ui:text:{bundle_id}",
            "输入文本",
            detail,
            command,
            requires_confirmation=True,
        )

    def peek_action_id(self, text: str) -> Optional[str]:
        """Classify partial speech without side effects or authority.

        Used only to decide how long to wait for the end of an utterance.
        Dictation-like text is never classified because ``propose`` stages it.
        """
        candidate = (text or "").strip()
        if not candidate or len(candidate) > 80:
            return None
        if re.search(r"输入|写入|写到|写进|type|enter|write|label", candidate, re.IGNORECASE):
            return None
        proposal = self.propose(candidate)
        return proposal.action_id if proposal is not None else None

    def propose(self, text: str) -> Optional[ActionProposal]:
        # Preserve user-authored spacing and punctuation for the only two text
        # destinations allowed in V1. The content is passed as a separate argv
        # value and is never interpolated into AppleScript or a shell command.
        netease_call = _parse_netease_tool_call(
            text,
            allow_contextual_followup=self._has_active_app_context("netease_music"),
        )
        if netease_call is not None:
            decision = self.action_kernel.preview(netease_call)
            if not decision.allowed:
                return None
            artist = str(netease_call.arguments["artist"])
            song = str(netease_call.arguments["song"])
            play = netease_call.name == "netease.search_and_play"
            return ActionProposal(
                netease_call.name.replace(".", ":"),
                "网易云音乐控制",
                (
                    f"在网易云音乐搜索 {artist} 的《{song}》并播放"
                    if play
                    else f"在网易云音乐搜索 {artist} 的《{song}》"
                ),
                ("action-kernel",),
                requires_confirmation=decision.requires_confirmation,
                tool_call=netease_call,
            )

        youtube_call = _parse_youtube_tool_call(text)
        if youtube_call is not None:
            decision = self.action_kernel.preview(youtube_call)
            if not decision.allowed:
                return None
            query = str(youtube_call.arguments["query"])
            if youtube_call.name == "youtube.search_and_play":
                index = int(youtube_call.arguments["index"])
                detail = f"在 YouTube 搜索“{query}”并播放第 {index} 个视频结果"
            else:
                detail = f"在 YouTube 搜索“{query}”"
            return ActionProposal(
                youtube_call.name.replace(".", ":"),
                "YouTube 控制",
                detail,
                ("action-kernel",),
                requires_confirmation=decision.requires_confirmation,
                tool_call=youtube_call,
            )

        text_input_match = re.fullmatch(
            r"(?:请)?(?:帮我)?(?:在)?(备忘录|notes|文本编辑|本编辑|编辑|textedit)(?:里|中)?输入[：:]?(.+)",
            text.strip(),
            flags=re.IGNORECASE | re.DOTALL,
        )
        if text_input_match:
            target_alias = text_input_match.group(1).lower()
            input_text = text_input_match.group(2).strip()
            if 1 <= len(input_text) <= 500 and not any(
                ord(char) < 32 and char not in "\n\t" for char in input_text
            ):
                bundle_id = _SAFE_TEXT_TARGETS[target_alias]
                return self._text_input_proposal(bundle_id, input_text)

        english_text_input_match = re.fullmatch(
            r"(?:please\s+)?(?:type|enter|write|label)\s+(.+?)\s+"
            r"(?:in|into|to)\s+(notes|text\s*edit|textedit)\s*[.!?]?\s*",
            text.strip(),
            flags=re.IGNORECASE | re.DOTALL,
        )
        if english_text_input_match:
            input_text = english_text_input_match.group(1).strip()
            target_alias = re.sub(
                r"\s+", "", english_text_input_match.group(2).lower()
            )
            if 1 <= len(input_text) <= 500 and not any(
                ord(char) < 32 and char not in "\n\t" for char in input_text
            ):
                return self._text_input_proposal(
                    _SAFE_TEXT_TARGETS[target_alias], input_text
                )

        pending_destination = re.fullmatch(
            r"(?:请)?(?:帮我)?(?:把它)?(?:输入|写)(?:到|进|入)(备忘录|notes|文本编辑|textedit)(?:里|中)?[,，。！？!?\s]*",
            text.strip(),
            flags=re.IGNORECASE,
        )
        if pending_destination and self._pending_text:
            target_alias = pending_destination.group(1).lower()
            bundle_id = _SAFE_TEXT_TARGETS[target_alias]
            return self._text_input_proposal(bundle_id, self._pending_text)

        staged_text_match = re.fullmatch(
            r"(?:请)?(?:帮我)?(?:输入|写入)[：:]?(.+)",
            text.strip(),
            flags=re.IGNORECASE | re.DOTALL,
        )
        if staged_text_match:
            staged_text = staged_text_match.group(1).strip().rstrip("。！？")
            if 1 <= len(staged_text) <= 500:
                self._pending_text = staged_text
                return ActionProposal(
                    "ui:text:staged",
                    "暂存输入内容",
                    "已记下输入内容，请说输入到备忘录或文本编辑器",
                    ("local-noop",),
                    requires_confirmation=False,
                )

        normalized = re.sub(r"[，。！？!?\s]+", "", text).lower().strip(".,;:")
        normalized = re.sub(r"(?:(?:一下)|啊|吧|呢|呀|呗)+$", "", normalized)

        targeted_window_match = re.fullmatch(
            r"(最小化|恢复|还原|全屏|进入全屏|退出全屏|取消全屏)(.+)",
            normalized,
        )
        if targeted_window_match:
            target = _WINDOW_TARGETS.get(targeted_window_match.group(2))
            if target:
                app_name, bundle_id = target
                verb = targeted_window_match.group(1)
                operation = {
                    "最小化": "minimize",
                    "恢复": "restore",
                    "还原": "restore",
                    "全屏": "fullscreen",
                    "进入全屏": "fullscreen",
                    "退出全屏": "exit-fullscreen",
                    "取消全屏": "exit-fullscreen",
                }[verb]
                detail_verb = {
                    "minimize": "最小化",
                    "restore": "恢复",
                    "fullscreen": "全屏显示",
                    "exit-fullscreen": "退出全屏",
                }[operation]
                return ActionProposal(
                    f"window:{operation}:{bundle_id}",
                    "窗口控制",
                    f"{detail_verb} {app_name}",
                    (
                        "osascript",
                        "-e",
                        _TARGET_WINDOW_SCRIPT,
                        bundle_id,
                        operation,
                    ),
                    requires_confirmation=False,
                )

        if normalized in {"点击取消", "按取消", "取消当前弹窗"}:
            return ActionProposal(
                "ui:cancel-dialog",
                "取消弹窗",
                "点击当前弹窗的取消按钮",
                ("osascript", "-e", _SAFE_CANCEL_SCRIPT),
                requires_confirmation=False,
            )

        for action_id, (phrases, detail, operation, requires_confirmation) in (
            _FRONT_WINDOW_SCRIPTS.items()
        ):
            if normalized in phrases:
                script = (
                    'tell application "System Events"\n'
                    'set frontProcess to first application process whose frontmost is true\n'
                    'tell frontProcess\n'
                    'if (count windows) = 0 then error "No front window"\n'
                    f'{operation}\n'
                    'end tell\nend tell'
                )
                return ActionProposal(
                    action_id,
                    "窗口控制",
                    detail,
                    ("osascript", "-e", script),
                    requires_confirmation=requires_confirmation,
                )

        for action_id, (phrases, detail, script, requires_confirmation) in (
            _CHROME_TAB_COMMANDS.items()
        ):
            if normalized in phrases:
                return ActionProposal(
                    action_id,
                    "Chrome 标签页",
                    detail,
                    ("osascript", "-e", script),
                    requires_confirmation=requires_confirmation,
                )

        for action_id, (phrases, detail, chrome_command) in (
            _CHROME_NAVIGATION_COMMANDS.items()
        ):
            if normalized in phrases:
                if action_id == "browser:back":
                    return self._chrome_back_proposal()
                script = (
                    'tell application "Google Chrome"\n'
                    'if (count windows) = 0 then error "No Chrome window"\n'
                    f'{chrome_command} active tab of front window\n'
                    'activate\nend tell'
                )
                return ActionProposal(
                    action_id,
                    "Chrome 导航",
                    detail,
                    ("osascript", "-e", script),
                    requires_confirmation=False,
                )

        find_match = re.fullmatch(
            rf"{_POLITE_PREFIX}(?:(?:在当前页面|页面内|页内)(?:查找|搜索)|查找)(.+)",
            normalized,
        )
        if find_match:
            needle = find_match.group(1).strip()
            if 1 <= len(needle) <= 80:
                return ActionProposal(
                    "browser:find",
                    "Chrome 页内查找",
                    f"在当前页面查找“{needle}”",
                    ("osascript", "-e", _CHROME_FIND_SCRIPT, json.dumps(needle)),
                    requires_confirmation=False,
                )

        site_match = re.fullmatch(
            rf"{_POLITE_PREFIX}(?:(?:用|在)?{_CHROME_ALIASES}(?:里)?打开|打开{_CHROME_ALIASES}(?:(?:并|然后|在谷歌浏览器)?打开)?)(.+)",
            normalized,
        )
        if site_match and site_match.group(1) in _SITES:
            site_name, site_url = _SITES[site_match.group(1)]
            return ActionProposal(
                f"browser:site:{site_name.lower()}",
                "打开网页",
                f"使用 Google Chrome 打开 {site_name}",
                ("open", "-a", "Google Chrome", site_url),
                requires_confirmation=False,
            )

        # Accept one common verbose rendering of the same bounded operation.
        # This is not general command chaining: the destination must still be
        # one of the fixed public sites, and execution remains a single `open`
        # call with a constant URL.
        verbose_site_match = re.fullmatch(
            rf"{_POLITE_PREFIX}(?:打开|启动|开启|开){_CHROME_ALIASES}"
            rf"(?:并|然后)(?:执行)?打开(.+?)(?:的操作)?",
            normalized,
        )
        if verbose_site_match and verbose_site_match.group(1) in _SITES:
            site_name, site_url = _SITES[verbose_site_match.group(1)]
            return ActionProposal(
                f"browser:site:{site_name.lower()}",
                "打开网页",
                f"使用 Google Chrome 打开 {site_name}",
                ("open", "-a", "Google Chrome", site_url),
                requires_confirmation=False,
            )

        direct_site_match = re.fullmatch(
            rf"{_POLITE_PREFIX}(?:打开|访问|进入)(.+)", normalized
        )
        if direct_site_match and direct_site_match.group(1) in _SITES:
            site_name, site_url = _SITES[direct_site_match.group(1)]
            return ActionProposal(
                f"browser:site:{site_name.lower()}",
                "打开网页",
                f"使用 Google Chrome 打开 {site_name}",
                ("open", "-a", "Google Chrome", site_url),
                requires_confirmation=False,
            )

        search_match = re.fullmatch(
            rf"{_POLITE_PREFIX}(?:(?:用|在)?(?:{_CHROME_ALIASES}|谷歌|google)(?:里|上)?)?(?:搜索|搜一下|搜(?!索|一下)|查一下)(.+)",
            normalized,
        )
        if search_match:
            query = search_match.group(1).strip()
            if 1 <= len(query) <= 120:
                search_url = "https://www.google.com/search?" + urllib.parse.urlencode(
                    {"q": query}
                )
                return ActionProposal(
                    "browser:search",
                    "搜索网页",
                    f"使用 Google Chrome 搜索“{query}”",
                    ("open", "-a", "Google Chrome", search_url),
                    requires_confirmation=False,
                )

        # The first syllables of a command can be clipped while switching from
        # the wake acknowledgement back to microphone capture. A bare exact
        # allowlisted app name is still unambiguous in command mode, and keeps
        # this recovery path closed to arbitrary application names.
        bare_app = _APPS.get(normalized)
        if bare_app:
            return ActionProposal(
                f"open:{bare_app}",
                "打开应用",
                f"打开 {bare_app}",
                ("open", "-a", bare_app),
                requires_confirmation=False,
            )

        app_match = re.fullmatch(
            rf"{_POLITE_PREFIX}(?:打开|启动|开启|开|切换到|切到|显示|open|launch|start|show|switchto)(.+)", normalized
        )
        if app_match:
            app_alias = app_match.group(1)
            app = _APPS.get(app_alias)
            if app is None and app_alias.endswith("app"):
                app = _APPS.get(app_alias[:-3])
            if app:
                return ActionProposal(
                    f"open:{app}",
                    "打开应用",
                    f"打开 {app}",
                    ("open", "-a", app),
                    requires_confirmation=False,
                )
            return None

        close_match = re.fullmatch(
            rf"{_POLITE_PREFIX}(?:关闭|退出|关掉|close|quit|exit)(.+)", normalized
        )
        if close_match:
            app = _APPS.get(close_match.group(1))
            if app and app != "Finder":
                script = f'tell application "{app}" to quit'
                return ActionProposal(
                    f"quit:{app}",
                    "关闭应用",
                    f"关闭 {app}",
                    ("osascript", "-e", script),
                    requires_confirmation=True,
                )
            return None

        if normalized in {"播放", "继续播放", "播放媒体"}:
            return _music_action("media:play")
        if normalized in {"暂停", "暂停播放", "暂停媒体"}:
            return _music_action("media:pause")
        if normalized in {"调高音量", "音量大一点", "增大音量"}:
            return self._volume_proposal("up", "将系统音量提高 10%")
        if normalized in {"调低音量", "音量小一点", "减小音量"}:
            return self._volume_proposal("down", "将系统音量降低 10%")
        if normalized in {"静音", "系统静音"}:
            return ActionProposal(
                "volume:mute",
                "音量控制",
                "将系统输出设为静音",
                ("osascript", "-e", "set volume with output muted"),
            )
        return None

    @staticmethod
    def _chrome_back_proposal() -> ActionProposal:
        return ActionProposal(
            "browser:back", "Chrome 导航", "返回上一页",
            ("osascript", "-e", _CHROME_BOUND_BACK_SCRIPT),
            requires_confirmation=False,
        )

    @staticmethod
    def _volume_command(direction: str) -> tuple[str, ...]:
        if direction == "mute":
            return ("osascript", "-e", "set volume with output muted")
        if direction not in {"up", "down"}:
            raise ValueError("unsupported volume direction")
        operator = "+" if direction == "up" else "-"
        script = (
            "set currentVolume to output volume of (get volume settings)\n"
            f"set newVolume to currentVolume {operator} 10\n"
            "if newVolume < 0 then set newVolume to 0\n"
            "if newVolume > 100 then set newVolume to 100\n"
            "set volume output volume newVolume"
        )
        return ("osascript", "-e", script)

    @staticmethod
    def _volume_proposal(direction: str, detail: str) -> ActionProposal:
        return ActionProposal(
            f"volume:{direction}",
            "音量控制",
            detail,
            ComputerActionService._volume_command(direction),
        )

    def authorize_action(
        self,
        *,
        task_id: str,
        turn_id: str,
        principal_id: str,
    ) -> ActionAuthorization:
        return self.action_kernel.issue_action_authorization(
            task_id=task_id,
            turn_id=turn_id,
            principal_id=principal_id,
            ttl_seconds=30.0,
        )

    def prepare(
        self,
        proposal: ActionProposal,
        *,
        authorization: ActionAuthorization,
    ) -> PreparedAction:
        """Bind mutable local state before any HUD steals foreground focus."""
        if not self.action_kernel.authorization_is_valid(authorization):
            raise ActionPreparationError(
                "authorization_required", "本次语音授权无效或已过期。"
            )
        if proposal.tool_call is not None:
            safe_proposal = self._canonical_tool_proposal(proposal.tool_call)
            decision = self.action_kernel.preview(proposal.tool_call)
            if safe_proposal is None or not decision.allowed:
                raise ActionPreparationError(
                    "tool_call_not_allowed", "这项工具调用未通过本地策略校验。"
                )
            safe_proposal = ActionProposal(
                safe_proposal.action_id,
                safe_proposal.title,
                safe_proposal.detail,
                safe_proposal.command,
                decision.requires_confirmation,
                proposal.tool_call,
            )
            return PreparedAction(
                safe_proposal,
                proposal.tool_call,
                decision.requires_confirmation,
            )

        safe_proposal = self._canonical_legacy_proposal(proposal)
        if safe_proposal is None:
            raise ActionPreparationError(
                "target_binding_not_implemented",
                "这项旧操作尚未完成目标绑定，为避免操作错窗口已拒绝执行。",
            )

        if safe_proposal.action_id == "ui:text:com.apple.TextEdit":
            try:
                tool_call = self.accessibility.prepare_focused_text_insert(
                    bundle_id="com.apple.TextEdit",
                    value=safe_proposal.command[-1],
                    authorization=authorization,
                )
            except AccessibilityPortError as exc:
                messages = {
                    "app_not_running": "请先打开文本编辑并聚焦要输入的文档。",
                    "focused_editor_not_unique": "请先在文本编辑中明确聚焦一个文档编辑区域。",
                    "accessibility_denied": "请先为 Jarvis 宿主开启辅助功能权限。",
                    "blocked_sensitive_control": "当前聚焦的是敏感输入控件，已拒绝输入。",
                }
                raise ActionPreparationError(
                    exc.code,
                    messages.get(exc.code, "无法安全绑定文本编辑目标。"),
                ) from None
            return PreparedAction(safe_proposal, tool_call, True)

        if safe_proposal.action_id.startswith("open:"):
            app_name = safe_proposal.action_id[len("open:") :]
            app_id = _LIFECYCLE_APP_IDS.get(app_name)
            if app_id is not None:
                return PreparedAction(
                    safe_proposal,
                    ToolCall("macos.app.open", {"app_id": app_id}),
                    False,
                )

        if safe_proposal.action_id.startswith("quit:"):
            app_name = safe_proposal.action_id[len("quit:") :]
            app_id = _LIFECYCLE_APP_IDS.get(app_name)
            if app_id is not None:
                try:
                    handle = self.applications.prepare_running_app(
                        app_id=app_id,
                        authorization=authorization,
                    )
                except ApplicationPortError as exc:
                    code = exc.code
                    messages = {
                        "app_not_running": "目标应用当前没有运行。",
                        "ambiguous_app_instance": "检测到多个应用实例，无法安全确定目标。",
                        "authorization_required": "本次语音授权无效或已过期。",
                    }
                    raise ActionPreparationError(
                        code,
                        messages.get(code, "无法安全绑定目标应用实例。"),
                    ) from None
                return PreparedAction(
                    safe_proposal,
                    ToolCall("macos.app.quit", {"app_handle": handle}),
                    True,
                )

        snapshot = self._capture_target_snapshot(safe_proposal)
        handle = secrets.token_urlsafe(32)
        record = _BoundLegacyAction(
            safe_proposal,
            authorization.task_id,
            authorization.turn_id,
            authorization.principal_id,
            authorization.token,
            snapshot,
        )
        with self._bound_lock:
            self._bound_actions[handle] = record
        tool_name = (
            "local.confirmed_action"
            if safe_proposal.requires_confirmation
            else "local.reversible_action"
        )
        return PreparedAction(
            safe_proposal,
            ToolCall(tool_name, {"action_handle": handle}),
            safe_proposal.requires_confirmation,
        )

    def issue_confirmation(
        self,
        prepared: PreparedAction,
        *,
        authorization: ActionAuthorization,
    ) -> ConfirmationGrant:
        return self.action_kernel.issue_confirmation_grant(
            prepared.tool_call,
            authorization=authorization,
            ttl_seconds=2.0,
        )

    def execute(
        self,
        prepared: PreparedAction,
        *,
        authorization: ActionAuthorization,
        confirmation: Optional[ConfirmationGrant] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> tuple[bool, str]:
        self.last_execution_result = None
        if not isinstance(prepared, PreparedAction):
            return False, "本机动作未经过安全绑定。"
        result = self.action_kernel.execute(
            prepared.tool_call,
            authorization=authorization,
            confirmation=confirmation,
            cancel_event=cancel_event,
        )
        self.last_execution_result = result
        return result.success, result.message

    def execute_plan(
        self,
        plan: ActionPlan,
        *,
        command: VerifiedCommand,
        authorization: ActionAuthorization,
        confirmations: Optional[Mapping[int, ConfirmationGrant]] = None,
        cancel_event: Optional[threading.Event] = None,
    ) -> ExecutionResult:
        """Execute one identity-bound plan through the shared policy kernel."""
        started_at = time.monotonic()
        self.last_execution_result = None
        self.last_plan_result = None
        if (
            not isinstance(plan, ActionPlan)
            or not isinstance(command, VerifiedCommand)
            or not isinstance(authorization, ActionAuthorization)
            or not plan.is_bound_to(command)
            or plan.task_id != authorization.task_id
            or plan.turn_id != authorization.turn_id
            or plan.principal_id != authorization.principal_id
        ):
            results = (
                ToolResult.rejected(
                    "任务计划与已验证语音或当前授权不匹配。",
                    error="plan_authorization_mismatch",
                ),
            )
        else:
            results = self.action_kernel.execute_plan(
                plan.steps,
                authorization=authorization,
                confirmations=confirmations,
                cancel_event=cancel_event,
            )
        completed_at = time.monotonic()
        report = ExecutionResult.from_tool_results(
            plan,
            results,
            started_at=started_at,
            completed_at=completed_at,
        )
        self.last_plan_result = report
        if results:
            self.last_execution_result = results[-1]
        self._update_app_context(plan.steps, results)
        return report

    def _has_active_app_context(self, app_id: str) -> bool:
        now = time.monotonic()
        with self._context_lock:
            context = self._active_app_context
            if context is None:
                return False
            stored_app_id, expires_at = context
            if expires_at <= now:
                self._active_app_context = None
                return False
            return stored_app_id == app_id

    def _update_app_context(
        self,
        calls: tuple[ToolCall, ...],
        results: tuple[ToolResult, ...],
    ) -> None:
        """Remember only a verified, bounded app target for immediate follow-ups."""
        now = time.monotonic()
        with self._context_lock:
            for call, result in zip(calls, results):
                if not result.success or not result.verified:
                    continue
                arguments = call.mutable_arguments()
                if call.name == "macos.app.open":
                    app_id = arguments.get("app_id")
                    self._active_app_context = (
                        (str(app_id), now + _NETEASE_CONTEXT_TTL_SECONDS)
                        if app_id == "netease_music"
                        else None
                    )
                elif call.name.startswith("netease."):
                    self._active_app_context = (
                        "netease_music",
                        now + _NETEASE_CONTEXT_TTL_SECONDS,
                    )

    def invalidate_authorizations(
        self,
        *,
        task_id: Optional[str] = None,
        turn_id: Optional[str] = None,
    ) -> None:
        self.action_kernel.invalidate_authorizations(
            task_id=task_id, turn_id=turn_id
        )
        self.accessibility.invalidate(task_id=task_id, turn_id=turn_id)
        self.applications.invalidate(task_id=task_id, turn_id=turn_id)
        with self._bound_lock:
            self._bound_actions = {
                handle: record
                for handle, record in self._bound_actions.items()
                if not (
                    (task_id is None or record.task_id == task_id)
                    and (turn_id is None or record.turn_id == turn_id)
                )
            }

    @staticmethod
    def _validate_bound_action(arguments: Mapping[str, Any]) -> Optional[str]:
        if set(arguments) != {"action_handle"}:
            return "unexpected_arguments"
        handle = arguments.get("action_handle")
        if not isinstance(handle, str) or not _BOUND_HANDLE_RE.fullmatch(handle):
            return "invalid_action_handle"
        return None

    @staticmethod
    def _canonical_tool_proposal(call: ToolCall) -> Optional[ActionProposal]:
        arguments = call.mutable_arguments()
        if call.name in {"netease.search", "netease.search_and_play"}:
            artist = arguments.get("artist")
            song = arguments.get("song")
            if not isinstance(artist, str) or not isinstance(song, str):
                return None
            play = call.name == "netease.search_and_play"
            return ActionProposal(
                call.name.replace(".", ":"),
                "网易云音乐控制",
                (
                    f"在网易云音乐搜索 {artist} 的《{song}》并播放"
                    if play
                    else f"在网易云音乐搜索 {artist} 的《{song}》"
                ),
                ("action-kernel",),
                tool_call=call,
            )
        if call.name == "youtube.search":
            query = arguments.get("query")
            if not isinstance(query, str):
                return None
            return ActionProposal(
                "youtube:search",
                "YouTube 控制",
                f"在 YouTube 搜索“{query}”",
                ("action-kernel",),
                tool_call=call,
            )
        if call.name == "youtube.search_and_play":
            query = arguments.get("query")
            index = arguments.get("index")
            if not isinstance(query, str) or not isinstance(index, int):
                return None
            return ActionProposal(
                "youtube:search_and_play",
                "YouTube 控制",
                f"在 YouTube 搜索“{query}”并播放第 {index} 个视频结果",
                ("action-kernel",),
                tool_call=call,
            )
        return None

    @classmethod
    def _canonical_legacy_proposal(
        cls, proposal: ActionProposal
    ) -> Optional[ActionProposal]:
        """Derive command and risk from an allowlisted action ID.

        ``proposal.command`` is treated only as untrusted structured input for
        the two actions that carry user data (Google query and Notes text).  It
        is never dispatched unless this method rebuilds a canonical command.
        """
        action_id = proposal.action_id
        if action_id in {"media:play", "media:pause"}:
            return _music_action(action_id)
        if action_id == "ui:text:staged" and proposal.command == ("local-noop",):
            return ActionProposal(
                action_id,
                "暂存输入内容",
                "已记下输入内容，请说输入到备忘录或文本编辑器",
                ("local-noop",),
                False,
            )

        if action_id.startswith("open:"):
            app_name = action_id[len("open:") :]
            if app_name not in _ALLOWED_APP_NAMES:
                return None
            return ActionProposal(
                action_id,
                "打开应用",
                f"打开 {app_name}",
                ("open", "-a", app_name),
                False,
            )

        if action_id.startswith("quit:"):
            app_name = action_id[len("quit:") :]
            if app_name not in _ALLOWED_APP_NAMES or app_name == "Finder":
                return None
            return ActionProposal(
                action_id,
                "关闭应用",
                f"关闭 {app_name}",
                ("osascript", "-e", f'tell application "{app_name}" to quit'),
                True,
            )

        site_url = _SITE_ACTIONS.get(action_id)
        if site_url is not None:
            site_name = action_id[len("browser:site:") :]
            return ActionProposal(
                action_id,
                "打开网页",
                f"使用 Google Chrome 打开 {site_name}",
                ("open", "-a", "Google Chrome", site_url),
                False,
            )

        if action_id == "browser:back":
            return cls._chrome_back_proposal()

        if action_id == "browser:search":
            if (
                len(proposal.command) != 4
                or proposal.command[:3] != ("open", "-a", "Google Chrome")
            ):
                return None
            search_url = cls._canonical_google_search_url(proposal.command[3])
            if search_url is None:
                return None
            query = urllib.parse.parse_qsl(
                urllib.parse.urlsplit(search_url).query,
                keep_blank_values=True,
            )[0][1]
            return ActionProposal(
                action_id,
                "搜索网页",
                f"使用 Google Chrome 搜索“{query}”",
                ("open", "-a", "Google Chrome", search_url),
                False,
            )

        targeted = re.fullmatch(
            r"window:(minimize|restore|fullscreen|exit-fullscreen):([A-Za-z0-9.]+)",
            action_id,
        )
        if targeted is not None:
            operation, bundle_id = targeted.groups()
            if bundle_id not in _ALLOWED_WINDOW_BUNDLES:
                return None
            return ActionProposal(
                action_id,
                "窗口控制",
                f"{operation} {bundle_id}",
                ("osascript", "-e", _TARGET_WINDOW_SCRIPT, bundle_id, operation),
                False,
            )

        if action_id in {
            "ui:text:com.apple.Notes",
            "ui:text:com.apple.TextEdit",
        }:
            if action_id == "ui:text:com.apple.Notes":
                valid_command = (
                    len(proposal.command) == 4
                    and proposal.command[:3]
                    == ("osascript", "-e", _NOTES_APPEND_SCRIPT)
                )
                input_text = proposal.command[3] if valid_command else None
            else:
                valid_command = (
                    len(proposal.command) == 5
                    and proposal.command[:4]
                    == (
                        "osascript",
                        "-e",
                        _SAFE_TEXT_INPUT_SCRIPT,
                        "com.apple.TextEdit",
                    )
                )
                input_text = proposal.command[4] if valid_command else None
            if (
                not valid_command
                or not isinstance(input_text, str)
                or not 1 <= len(input_text) <= 500
                or any(
                    ord(char) < 32 and char not in "\n\t"
                    for char in input_text
                )
            ):
                return None
            return ActionProposal(
                action_id,
                "输入文本",
                (
                    f"向当前选中的备忘录末尾追加“{input_text}”"
                    if action_id == "ui:text:com.apple.Notes"
                    else f"向文本编辑中已聚焦的文档插入“{input_text}”"
                ),
                (
                    ("osascript", "-e", _NOTES_APPEND_SCRIPT, input_text)
                    if action_id == "ui:text:com.apple.Notes"
                    else (
                        "osascript",
                        "-e",
                        _SAFE_TEXT_INPUT_SCRIPT,
                        "com.apple.TextEdit",
                        input_text,
                    )
                ),
                True,
            )

        if action_id in {"volume:up", "volume:down", "volume:mute"}:
            direction = action_id[len("volume:") :]
            detail = {
                "up": "将系统音量提高 10%",
                "down": "将系统音量降低 10%",
                "mute": "将系统输出设为静音",
            }[direction]
            return ActionProposal(
                action_id,
                "音量控制",
                detail,
                cls._volume_command(direction),
                True,
            )
        return None

    @staticmethod
    def _canonical_google_search_url(candidate: str) -> Optional[str]:
        if not isinstance(candidate, str) or len(candidate) > 2_048:
            return None
        try:
            parsed = urllib.parse.urlsplit(candidate)
            _ = parsed.port
        except ValueError:
            return None
        if (
            parsed.scheme != "https"
            or parsed.netloc != "www.google.com"
            or parsed.hostname != "www.google.com"
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port is not None
            or parsed.path != "/search"
            or parsed.fragment
        ):
            return None
        pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if len(pairs) != 1 or pairs[0][0] != "q":
            return None
        query = pairs[0][1]
        if not 1 <= len(query) <= 120 or _CONTROL_TEXT_RE.search(query):
            return None
        return "https://www.google.com/search?" + urllib.parse.urlencode({"q": query})

    def _capture_target_snapshot(
        self, proposal: ActionProposal
    ) -> Mapping[str, Any]:
        if proposal.action_id == "browser:back":
            state = self._read_chrome_tab()
            if state is None:
                raise ActionPreparationError(
                    "target_binding_failed", "找不到可验证的 Chrome 标签页。"
                )
            return {"chrome_tab": state}

        if proposal.action_id == "ui:text:com.apple.Notes":
            result = self._run_script(_NOTES_SELECTED_ID_SCRIPT)
            if result.returncode != 0:
                message = (
                    "请先在备忘录中明确选中一条笔记，再重新执行。"
                    if "Exactly one note must be selected" in (result.stderr or "")
                    else "无法绑定当前备忘录目标。"
                )
                raise ActionPreparationError("target_binding_failed", message)
            note_id = (result.stdout or "").strip()
            if not note_id or _CONTROL_TEXT_RE.search(note_id):
                raise ActionPreparationError(
                    "target_binding_failed", "备忘录目标标识无效。"
                )
            return {"note_id": note_id}
        if proposal.action_id.startswith("volume:"):
            return self._read_volume_state()
        return {}

    def _execute_reversible_bound_action(
        self,
        arguments: Mapping[str, Any],
        context: ExecutionContext,
        cancel_event: Optional[threading.Event],
    ) -> ToolResult:
        return self._execute_bound_action(
            arguments,
            context,
            cancel_event,
            expected_confirmation=False,
        )

    def _execute_confirmed_bound_action(
        self,
        arguments: Mapping[str, Any],
        context: ExecutionContext,
        cancel_event: Optional[threading.Event],
    ) -> ToolResult:
        return self._execute_bound_action(
            arguments,
            context,
            cancel_event,
            expected_confirmation=True,
        )

    def _execute_bound_action(
        self,
        arguments: Mapping[str, Any],
        context: ExecutionContext,
        cancel_event: Optional[threading.Event],
        *,
        expected_confirmation: bool,
    ) -> ToolResult:
        handle = str(arguments["action_handle"])
        with self._bound_lock:
            record = self._bound_actions.pop(handle, None)
        if record is None:
            return ToolResult.rejected(
                "本机动作句柄无效或已使用。", error="stale_action_handle"
            )
        if record.proposal.requires_confirmation is not expected_confirmation:
            return ToolResult.rejected(
                "本机动作风险级别与执行入口不匹配。",
                error="action_risk_mismatch",
            )
        if (
            record.task_id != context.task_id
            or record.turn_id != context.turn_id
            or record.principal_id != context.principal_id
            or record.authorization_token != context.authorization_token
        ):
            return ToolResult.rejected(
                "本机动作与当前授权不匹配。", error="stale_action_handle"
            )
        if cancel_event is not None and cancel_event.is_set():
            return ToolResult.rejected("操作已取消。", error="cancelled")

        proposal = record.proposal
        if self.system != "Darwin":
            return ToolResult.rejected(
                "这项电脑操作目前只支持 macOS。", error="unsupported_platform"
            )
        if proposal.command == ("local-noop",):
            return ToolResult(
                True,
                True,
                proposal.detail,
                observation={"action_id": proposal.action_id},
                evidence=({"kind": "local_state_updated", "ok": True},),
            )

        command = proposal.command
        if proposal.action_id == "browser:back":
            command = (*command, *record.target_snapshot["chrome_tab"])
        if proposal.action_id == "ui:text:com.apple.Notes":
            command = (
                "osascript",
                "-e",
                _NOTES_BOUND_APPEND_SCRIPT,
                str(record.target_snapshot["note_id"]),
                proposal.command[-1],
            )
        executable = _LOCAL_EXECUTABLES.get(command[0])
        if not executable:
            return ToolResult.rejected(
                f"缺少执行 {proposal.title} 所需的本机工具。",
                error="missing_local_tool",
            )
        try:
            dispatched = subprocess.run(
                [executable, *command[1:]],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except Exception:
            return ToolResult.rejected(
                f"{proposal.title}执行失败。", error="dispatch_failed"
            )
        dispatch_evidence = {
            "kind": "local_dispatch",
            "ok": dispatched.returncode == 0,
            "program": command[0],
        }
        if dispatched.returncode != 0:
            stderr = dispatched.stderr or ""
            if (
                proposal.action_id == "ui:text:com.apple.Notes"
                and "Exactly one note must be selected" in stderr
            ):
                message = "请先在备忘录中明确选中一条笔记，再重新执行。"
            elif "STALE_TARGET" in stderr:
                message = "确认期间操作目标已变化，已拒绝执行。"
            else:
                message = f"{proposal.title}未能完成。"
            return ToolResult(
                False,
                False,
                message,
                evidence=(dispatch_evidence,),
                error="dispatch_failed",
            )

        verified, postcondition = self._verify_legacy_postcondition(
            proposal, record.target_snapshot, dispatched, cancel_event
        )
        evidence = (
            dispatch_evidence,
            {
                "kind": "local_postcondition",
                "ok": verified,
                "postcondition": postcondition,
            },
        )
        if not verified:
            return ToolResult(
                False,
                False,
                "动作已发出，但没有验证到目标状态。",
                evidence=evidence,
                error="postcondition_not_verified",
            )
        if proposal.action_id.startswith("ui:text:"):
            self._pending_text = None
        return ToolResult(
            True,
            True,
            f"已完成：{proposal.detail}。",
            observation={"action_id": proposal.action_id},
            evidence=evidence,
        )

    def _verify_legacy_postcondition(
        self,
        proposal: ActionProposal,
        snapshot: Mapping[str, Any],
        dispatched: subprocess.CompletedProcess[str],
        cancel_event: Optional[threading.Event],
    ) -> tuple[bool, str]:
        action_id = proposal.action_id
        if action_id in {"media:play", "media:pause"}:
            expected = "playing" if action_id == "media:play" else "paused"
            return (dispatched.stdout or "").strip() == expected, "music_player_state"
        if action_id.startswith("open:"):
            app_name = proposal.command[2]
            return self._poll_script_boolean(
                _APP_RUNNING_STATE_SCRIPT,
                (app_name, "active"),
                True,
                cancel_event,
            ), "app_running"
        if action_id.startswith("quit:"):
            app_name = action_id[len("quit:") :]
            return self._poll_script_boolean(
                _APP_RUNNING_STATE_SCRIPT,
                (app_name, "stopped"),
                True,
                cancel_event,
            ), "app_not_running"
        if action_id == "browser:back":
            before = snapshot["chrome_tab"]
            deadline = time.monotonic() + 1.0
            while time.monotonic() < deadline:
                if cancel_event is not None and cancel_event.is_set():
                    break
                after = self._read_chrome_tab()
                if after is None or after[:2] != before[:2]:
                    break
                if after[2] != before[2]:
                    return True, "chrome_bound_tab_url_changed"
                time.sleep(0.1)
            return False, "chrome_bound_tab_url_changed"
        if action_id.startswith("browser:site:") or action_id == "browser:search":
            expected_url = proposal.command[-1]
            return self._poll_script_boolean(
                _CHROME_HAS_URL_SCRIPT, (expected_url,), True, cancel_event
            ), "browser_url_present"
        targeted = re.fullmatch(
            r"window:(minimize|restore|fullscreen|exit-fullscreen):([A-Za-z0-9.]+)",
            action_id,
        )
        if targeted:
            operation, bundle_id = targeted.groups()
            return self._poll_script_boolean(
                _TARGET_WINDOW_STATE_SCRIPT,
                (bundle_id, operation),
                True,
                cancel_event,
            ), "window_state_matches"
        if action_id == "ui:text:com.apple.Notes":
            returned_id = (dispatched.stdout or "").strip()
            return (
                returned_id == str(snapshot.get("note_id", "")),
                "bound_note_contains_text",
            )
        if action_id.startswith("volume:"):
            try:
                after = self._read_volume_state()
            except ActionPreparationError:
                return False, "volume_state_unavailable"
            before_volume = snapshot.get("output_volume")
            after_volume = after.get("output_volume")
            if action_id == "volume:mute":
                return after.get("muted") is True, "output_muted"
            if not isinstance(before_volume, int) or not isinstance(after_volume, int):
                return False, "volume_state_unavailable"
            if action_id == "volume:up":
                return after_volume == min(100, before_volume + 10), "volume_increased"
            return after_volume == max(0, before_volume - 10), "volume_decreased"
        return False, "unsupported_postcondition"

    def _read_chrome_tab(self) -> Optional[tuple[str, str, str]]:
        result = self._run_script(_CHROME_TAB_STATE_SCRIPT)
        output = (result.stdout or "").splitlines()
        if (result.returncode != 0 or len(output) != 3
                or not output[0].isdigit() or not output[1].isdigit()
                or not output[2] or _CONTROL_TEXT_RE.search(output[2])):
            return None
        return output[0], output[1], output[2]

    def _poll_script_boolean(
        self,
        script: str,
        arguments: tuple[str, ...],
        expected: bool,
        cancel_event: Optional[threading.Event],
    ) -> bool:
        deadline = time.monotonic() + 2.5
        while time.monotonic() <= deadline:
            if cancel_event is not None and cancel_event.is_set():
                return False
            result = self._run_script(script, *arguments)
            if result.returncode == 0:
                observed = (result.stdout or "").strip().lower() == "true"
                if observed is expected:
                    return True
            time.sleep(0.1)
        return False

    def _read_volume_state(self) -> Mapping[str, Any]:
        result = self._run_script(_VOLUME_STATE_SCRIPT)
        lines = (result.stdout or "").splitlines()
        if result.returncode != 0 or len(lines) != 2:
            raise ActionPreparationError(
                "target_binding_failed", "无法读取当前音量状态。"
            )
        try:
            volume = int(lines[0].strip())
        except ValueError as exc:
            raise ActionPreparationError(
                "target_binding_failed", "当前音量状态无效。"
            ) from exc
        muted = lines[1].strip().lower() == "true"
        if not 0 <= volume <= 100:
            raise ActionPreparationError(
                "target_binding_failed", "当前音量状态无效。"
            )
        return {"output_volume": volume, "muted": muted}

    @staticmethod
    def _run_script(script: str, *arguments: str) -> subprocess.CompletedProcess[str]:
        executable = "/usr/bin/osascript"
        try:
            return subprocess.run(
                [executable, "-e", script, *arguments],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
        except Exception:
            return subprocess.CompletedProcess(
                [executable, "-e", script, *arguments],
                1,
                stdout="",
                stderr="local script failed",
            )
