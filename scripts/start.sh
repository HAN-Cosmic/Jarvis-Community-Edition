#!/bin/bash
# 语音助手启动脚本

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
PROJECT_DIR="$( cd "${SCRIPT_DIR}/.." && pwd )"
VENV_PYTHON="${PROJECT_DIR}/venv/bin/python"

# ── 芯片检测，自动选择最优 provider ────────────────────
if [[ $(uname -m) == "arm64" ]]; then
    PROVIDER="coreml"
elif [[ $(uname -m) == "x86_64" ]]; then
    PROVIDER="mps"
else
    PROVIDER="cpu"
fi
echo "[启动] 检测到芯片架构: $(uname -m)，使用 provider: $PROVIDER"

if [ ! -f "$VENV_PYTHON" ]; then
    echo "错误: 虚拟环境不存在，请先创建: python3 -m venv venv && source venv/bin/activate && pip install -r requirements.txt"
    exit 1
fi

# macOS 原生 Voice Processing 输入提供系统级回声消除。源码更新或二进制
# 缺失时自动构建；构建失败不阻断启动，Python 会明确回退 PortAudio。
VOICE_CAPTURE_SOURCE="${PROJECT_DIR}/native/macos_voice_capture.swift"
VOICE_CAPTURE_BIN="${PROJECT_DIR}/.tools/macos_voice_capture"
if [[ "$(uname -s)" == "Darwin" ]] && { [ ! -x "$VOICE_CAPTURE_BIN" ] || [ "$VOICE_CAPTURE_SOURCE" -nt "$VOICE_CAPTURE_BIN" ]; }; then
    echo "[音频] 构建 macOS Voice Processing 输入助手..."
    if ! "${SCRIPT_DIR}/build_macos_voice_capture.sh"; then
        echo "[音频] 原生输入助手构建失败，将回退 PortAudio"
    fi
fi

# The Accessibility helper is a fixed-protocol native boundary.  Rebuild it
# when its source changes; failure keeps UI tools unavailable rather than
# falling back to frontmost-window AppleScript.
ACCESSIBILITY_SOURCE="${PROJECT_DIR}/native/macos_accessibility_control.swift"
ACCESSIBILITY_BIN="${PROJECT_DIR}/.tools/Jarvis Accessibility Helper.app/Contents/MacOS/JarvisAccessibilityHelper"
if [[ "$(uname -s)" == "Darwin" ]] && { [ ! -x "$ACCESSIBILITY_BIN" ] || [ "$ACCESSIBILITY_SOURCE" -nt "$ACCESSIBILITY_BIN" ]; }; then
    echo "[操作] 构建 macOS Accessibility 助手..."
    if ! "${SCRIPT_DIR}/build_macos_accessibility_control.sh"; then
        echo "[操作] Accessibility 助手构建失败；通用界面操作保持禁用"
    fi
fi

# NetEase uses a narrow native adapter so Chinese query text is pasted as
# Unicode and verified by the target window instead of going through IME key
# simulation or the slow general-purpose Computer Use path.
NETEASE_SOURCE="${PROJECT_DIR}/native/netease_music_control.swift"
NETEASE_BIN="${PROJECT_DIR}/.tools/netease_music_control"
if [[ "$(uname -s)" == "Darwin" ]] && { [ ! -x "$NETEASE_BIN" ] || [ "$NETEASE_SOURCE" -nt "$NETEASE_BIN" ]; }; then
    echo "[操作] 构建网易云音乐执行器..."
    if ! "${SCRIPT_DIR}/build_netease_music_control.sh"; then
        echo "[操作] 网易云音乐执行器构建失败；专用搜索和播放保持禁用"
    fi
fi

# Do not terminate arbitrary processes occupying a local port.
if /usr/bin/curl -q --noproxy '*' --max-time 1 -fsS http://127.0.0.1:19790/status 2>/dev/null | grep -q 'jarvis-community-voice'; then
    exit 0
fi

OVERLAY="$PROJECT_DIR/assistant_overlay/build/macos/Build/Products/Release/assistant_overlay.app"
if [[ ! -d "$OVERLAY" ]]; then
    echo "Build the community overlay first" >&2; exit 1
fi
/usr/bin/open "$OVERLAY" || exit 1
cd "$PROJECT_DIR" || exit 1
exec "$VENV_PYTHON" -u "$PROJECT_DIR/src/main.py" --provider "$PROVIDER" "$@"
