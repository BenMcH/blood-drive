#!/bin/sh
# Build the optional click-through Wayland layer-shell overlay helper.
# Requires: wayland-scanner, libwayland-dev, wayland-protocols, libcairo2-dev, clang.
set -eu
cd "$(dirname "$0")"
mkdir -p generated
wayland-scanner client-header protocols/wlr-layer-shell-unstable-v1.xml generated/wlr-layer-shell-unstable-v1-client-protocol.h
wayland-scanner private-code protocols/wlr-layer-shell-unstable-v1.xml generated/wlr-layer-shell-protocol.c
wayland-scanner client-header /usr/share/wayland-protocols/stable/xdg-shell/xdg-shell.xml generated/xdg-shell-client-protocol.h
wayland-scanner private-code /usr/share/wayland-protocols/stable/xdg-shell/xdg-shell.xml generated/xdg-shell-protocol.c
clang -O2 -Wall -Wextra -Wno-unused-parameter -Igenerated -o bd-overlay bd-overlay.c generated/wlr-layer-shell-protocol.c generated/xdg-shell-protocol.c -lwayland-client -lcairo -lm
echo "built helpers/bd-overlay"
