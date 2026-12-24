#!/bin/sh
# Headless Sway integration smoke test for blood-drive:
#   capture (grim) + overlay helper (layer-shell) + status probe.
# Optional: --with-input runs uinput move/click/type/key/scroll as root and
# records kernel input events with scripts/monitor_input.py.
set -eu
cd "$(dirname "$0")/.."
BIN="$PWD/blood-drive"
[ -x "$BIN" ] || { echo "build blood-drive first (BLOOD_CPU=generic blood build --release -o blood-drive)" >&2; exit 1; }
[ -x helpers/bd-overlay ] || sh helpers/build-overlay.sh
WITH_INPUT=0
[ "${1:-}" = "--with-input" ] && WITH_INPUT=1
for t in sway grim; do command -v "$t" >/dev/null || { echo "$t is required" >&2; exit 1; }; done

RUNDIR=$(mktemp -d /tmp/bd-wayland.XXXXXX)
export XDG_RUNTIME_DIR="$RUNDIR"
export WLR_BACKENDS=headless WLR_HEADLESS_OUTPUTS=1 WLR_LIBINPUT_NO_DEVICES=1 WLR_RENDERER=pixman XDG_CURRENT_DESKTOP=sway
: > "$RUNDIR/sway.conf"
sway --unsupported-gpu -c "$RUNDIR/sway.conf" >"$RUNDIR/sway.log" 2>&1 &
SWAY_PID=$!
cleanup() {
  kill "$SWAY_PID" 2>/dev/null || true
  wait "$SWAY_PID" 2>/dev/null || true
  rm -rf "$RUNDIR"
}
trap cleanup EXIT
i=0
while [ $i -lt 50 ]; do
  ls "$XDG_RUNTIME_DIR"/wayland-* >/dev/null 2>&1 && break
  sleep 0.1
  i=$((i + 1))
done
export WAYLAND_DISPLAY=$(ls "$XDG_RUNTIME_DIR" | grep '^wayland-' | grep -v lock | head -1)
export SWAYSOCK=$(ls "$XDG_RUNTIME_DIR"/sway-ipc.* 2>/dev/null | head -1)
[ -n "$WAYLAND_DISPLAY" ] || { echo "sway did not start"; cat "$RUNDIR/sway.log"; exit 1; }

echo "== doctor =="
"$BIN" doctor
echo "== observe =="
"$BIN" observe --out "$RUNDIR/base.png" > "$RUNDIR/observe.json"
python3 - "$RUNDIR/observe.json" <<'PY'
import base64, json, sys
d = json.load(open(sys.argv[1]))
print({k: v for k, v in d.items() if k != "png_base64"})
print("png_bytes", len(base64.b64decode(d["png_base64"])))
PY
grim -t png "$RUNDIR/before.png"
echo "== annotate =="
"$BIN" annotate --actions '[{"name":"mark","x":500,"y":500,"label":"target","color":"blue"},{"name":"arrow","x":100,"y":100,"x2":500,"y2":500,"color":"red"}]'
sleep 0.6
grim -t png "$RUNDIR/after.png"
python3 - "$RUNDIR/before.png" "$RUNDIR/after.png" <<'PY'
import sys
try:
    from PIL import Image, ImageChops
    import numpy as np
    a = Image.open(sys.argv[1]).convert("RGB")
    b = Image.open(sys.argv[2]).convert("RGB")
    d = np.array(ImageChops.difference(a, b))
    changed = int((d.sum(axis=2) > 20).sum())
    print("overlay_changed_pixels", changed)
    if changed < 200:
        raise SystemExit("overlay did not draw")
except ImportError:
    print("Pillow/numpy unavailable; skipping pixel diff")
PY
"$BIN" annotate --actions '[{"name":"clear"}]'

if [ "$WITH_INPUT" = 1 ]; then
  echo "== uinput input (sudo) =="
  [ "$(id -u)" -eq 0 ] || SUDO=sudo
  ${SUDO:-} python3 scripts/monitor_input.py 6 > "$RUNDIR/input.log" 2>&1 &
  MPID=$!
  sleep 0.2
  for cmd in "move 640 360" "click 640 360" "type hi" "key ctrl+a" "scroll 0 2"; do
    # shellcheck disable=SC2086
    ${SUDO:-} env XDG_RUNTIME_DIR="$XDG_RUNTIME_DIR" WAYLAND_DISPLAY="$WAYLAND_DISPLAY" XDG_CURRENT_DESKTOP=sway BLOOD_DRIVE_INPUT=uinput PATH="$PATH" "$BIN" $cmd
    sleep 0.15
  done
  wait $MPID || true
  echo "recorded input events:"
  grep -E 'event[0-9]+ (ABS|REL|KEY|SYN)' "$RUNDIR/input.log" | grep -v 'event[0-4] ' | tail -40 || true
fi
echo "OK"
