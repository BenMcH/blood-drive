#!/bin/sh
# Build the optional click-through native X11 overlay daemon helper.
# Requires: clang (or cc), libx11-dev, libxext-dev, libxrender-dev,
# libcairo2-dev (Ubuntu/Debian: apt install clang libx11-dev libxext-dev
# libxrender-dev libcairo2-dev).
set -eu
cd "$(dirname "$0")"
CC="${CC:-clang}"
if ! command -v "$CC" >/dev/null 2>&1; then
  CC=cc
fi
X11_CFLAGS="$(pkg-config --cflags x11 xext xrender cairo 2>/dev/null || true)"
X11_LIBS="$(pkg-config --libs x11 xext xrender cairo 2>/dev/null || echo '-lX11 -lXext -lXrender -lcairo')"
# shellcheck disable=SC2086
"$CC" -O2 -Wall -Wextra -Wno-unused-parameter $X11_CFLAGS -o bd-x11-overlay bd-x11-overlay.c $X11_LIBS -lm
echo "built helpers/bd-x11-overlay"
