#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$( cd "$( dirname "${BASH_SOURCE[0]}" )" && pwd )"
PROJECT_DIR="$( cd "${SCRIPT_DIR}/.." && pwd )"
SOURCE="${PROJECT_DIR}/native/netease_music_control.swift"
OUTPUT="${PROJECT_DIR}/.tools/netease_music_control"

mkdir -p "${PROJECT_DIR}/.tools"
xcrun swiftc -O \
    -framework AppKit \
    -framework CoreGraphics \
    -framework Foundation \
    -framework Vision \
    "${SOURCE}" -o "${OUTPUT}"
chmod 755 "${OUTPUT}"
