#!/bin/sh
# Build the native macOS input/AX and click-through overlay helpers.
# Requires Xcode Command Line Tools (clang + macOS SDK). Run on macOS:
#   sh helpers/macos/build-helper.sh
set -eu
cd "$(dirname "$0")"
CLANG="${CLANG:-clang}"
"$CLANG" -O2 -Wall -Wextra -Wno-unused-parameter \
  -o bd-macos-input bd-macos-input.m \
  -framework ApplicationServices -framework CoreGraphics -framework Foundation
"$CLANG" -O2 -fobjc-arc -Wall -Wextra -Wno-unused-parameter \
  -o bd-macos-overlay bd-macos-overlay.m \
  -framework Cocoa -framework ApplicationServices -framework CoreGraphics -framework Foundation
"$CLANG" -O2 -fobjc-arc -Wall -Wextra -Wno-unused-parameter \
  -o bd-macos-stop bd-macos-stop.m \
  -framework Cocoa -framework ApplicationServices -framework CoreGraphics -framework Foundation
echo "built helpers/macos/bd-macos-input, bd-macos-overlay and bd-macos-stop"
