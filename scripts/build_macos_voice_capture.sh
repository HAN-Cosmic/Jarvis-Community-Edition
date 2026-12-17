#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
SOURCE="${PROJECT_DIR}/native/macos_voice_capture.swift"
OUTPUT="${PROJECT_DIR}/.tools/macos_voice_capture"

mkdir -p "${PROJECT_DIR}/.tools"
xcrun swiftc -O -framework AVFoundation -framework Foundation "${SOURCE}" -o "${OUTPUT}"
echo "Built ${OUTPUT}"
