#!/bin/bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
SOURCE="${PROJECT_DIR}/native/macos_accessibility_control.swift"
BUNDLE="${PROJECT_DIR}/.tools/Jarvis Accessibility Helper.app"
CONTENTS="${BUNDLE}/Contents"
OUTPUT="${CONTENTS}/MacOS/JarvisAccessibilityHelper"
INFO_PLIST="${CONTENTS}/Info.plist"

mkdir -p "${CONTENTS}/MacOS"
xcrun swiftc -O \
    -framework AppKit \
    -framework ApplicationServices \
    -framework Foundation \
    "${SOURCE}" -o "${OUTPUT}"
chmod 755 "${OUTPUT}"

/usr/bin/plutil -create xml1 "${INFO_PLIST}"
/usr/bin/plutil -insert CFBundleDevelopmentRegion -string en "${INFO_PLIST}"
/usr/bin/plutil -insert CFBundleDisplayName -string "Jarvis Accessibility Helper" "${INFO_PLIST}"
/usr/bin/plutil -insert CFBundleExecutable -string JarvisAccessibilityHelper "${INFO_PLIST}"
/usr/bin/plutil -insert CFBundleIdentifier -string com.community.jarvis.accessibility-helper "${INFO_PLIST}"
/usr/bin/plutil -insert CFBundleInfoDictionaryVersion -string 6.0 "${INFO_PLIST}"
/usr/bin/plutil -insert CFBundleName -string "Jarvis Accessibility Helper" "${INFO_PLIST}"
/usr/bin/plutil -insert CFBundlePackageType -string APPL "${INFO_PLIST}"
/usr/bin/plutil -insert CFBundleShortVersionString -string 1.0 "${INFO_PLIST}"
/usr/bin/plutil -insert CFBundleVersion -string 1 "${INFO_PLIST}"
/usr/bin/plutil -insert LSBackgroundOnly -bool true "${INFO_PLIST}"

/usr/bin/codesign --force --sign - --identifier \
    com.community.jarvis.accessibility-helper "${BUNDLE}"
echo "Built ${BUNDLE}"
