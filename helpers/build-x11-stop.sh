#!/bin/sh
# Build the optional X11 double-Esc emergency-stop helper.
# Requires libx11-dev (Xlib + XKBlib); clang/gcc.
set -eu
cd "$(dirname "$0")"
CC="${CC:-cc}"
CFLAGS_X11="$(pkg-config --cflags x11 2>/dev/null || true)"
LIBS_X11="$(pkg-config --libs x11 2>/dev/null || echo '-lX11')"
# shellcheck disable=SC2086
"$CC" -O2 -Wall -Wextra -Wno-unused-parameter $CFLAGS_X11 -o bd-x11-stop bd-x11-stop.c $LIBS_X11
echo "built helpers/bd-x11-stop"
