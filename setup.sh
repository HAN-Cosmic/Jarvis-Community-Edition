#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
[[ -f CONFIGURATION.md && -f scripts/models.py ]] || exit 1
if [[ $# -gt 1 || ( $# -eq 1 && "$1" != "--check" ) ]]; then
    echo "Usage: ./setup.sh [--check]" >&2
    exit 2
fi
failed=0
check() {
    local label="$1"
    shift
    if "$@" >/dev/null 2>&1; then
        echo "[通过] $label"
    else
        echo "[缺失或不可用] $label" >&2
        failed=1
    fi
}
check macOS test "$(uname -s)" = Darwin
python=python3.11
if [[ -x venv/bin/python ]]; then
    python=venv/bin/python
fi
check "Python 3.11" "$python" -B -c 'import sys; assert sys.version_info[:2] == (3, 11)'
check "Xcode macOS SDK" xcrun --sdk macosx --show-sdk-path
check "Xcode" xcodebuild -version
check "Flutter" command -v flutter
check "CocoaPods" command -v pod
check "macOS 语音工具" command -v say
[[ $failed == 0 ]] || exit 1
if [[ ${1:-} == "--check" ]]; then
    echo "基础环境检查完成。未验证模型、麦克风或云端账号。"
    exit 0
fi
if [[ ! -x venv/bin/python ]]; then
    python3.11 -m venv venv
fi
venv/bin/python -m pip install -r requirements.txt
(cd assistant_overlay && flutter pub get && flutter build macos --release)
venv/bin/python scripts/configure.py --first-run
echo "准备完成。运行 ./scripts/start.sh 启动。"
