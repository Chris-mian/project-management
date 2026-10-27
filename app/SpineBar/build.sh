#!/bin/bash
# Compile SpineBar and assemble it into a launchable .app bundle.
# No Xcode project: one Swift file, swiftc, and a hand-written Info.plist.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_NAME="SpineBar"
BUILD_DIR="${1:-$HERE/build}"
BUNDLE="$BUILD_DIR/$APP_NAME.app"
MACOS_DIR="$BUNDLE/Contents/MacOS"

rm -rf "$BUNDLE"
mkdir -p "$MACOS_DIR"

swiftc -O \
  -target "$(uname -m)-apple-macosx13.0" \
  -framework Cocoa -framework WebKit \
  -o "$MACOS_DIR/$APP_NAME" \
  "$HERE/Sources/main.swift"

cp "$HERE/Info.plist" "$BUNDLE/Contents/Info.plist"

echo "built $BUNDLE"
