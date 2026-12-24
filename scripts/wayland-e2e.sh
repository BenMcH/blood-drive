#!/bin/sh
# Headless Sway integration smoke test for blood-drive:
#   capture (grim) + persistent layer-shell overlay daemon (accumulation,
#   on-screen text, TTL expiry, clear, emergency stop) + status probe.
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
  if [ -n "${OVERLAY_PID:-}" ]; then kill "$OVERLAY_PID" 2>/dev/null || true; fi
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
# Provider keys must never reach helper daemons; set sentinels to prove it.
export OPENAI_API_KEY=sk-e2e-must-not-reach-overlay
export BLOOD_DRIVE_API_KEY=sk-e2e-another-secret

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

echo "== annotate 1: mark + arrow =="
"$BIN" annotate --actions '[{"name":"mark","x":250,"y":250,"label":"target","color":"blue"},{"name":"arrow","x":150,"y":150,"x2":550,"y2":450,"color":"red"}]'
sleep 0.4
grim -t png "$RUNDIR/after1.png"
OVERLAY_PID=$(ps -eo pid,args | grep "[b]d-overlay --daemon --socket $XDG_RUNTIME_DIR/blood-drive-overlay.sock" | awk '{print $1}' | head -1)
[ -n "$OVERLAY_PID" ] || { echo "persistent overlay daemon not running" >&2; exit 1; }
echo "overlay daemon pid=$OVERLAY_PID"
[ "$(stat -c '%a' "$XDG_RUNTIME_DIR/blood-drive-overlay.sock")" = "600" ] || { echo "socket mode is not 600" >&2; exit 1; }
[ "$(stat -c '%a' "$XDG_RUNTIME_DIR")" = "700" ] || { echo "runtime dir mode is not 700" >&2; exit 1; }
tr '\0' '\n' < "/proc/$OVERLAY_PID/environ" > "$RUNDIR/overlay.env"
! grep -q "sk-e2e-must-not-reach-overlay" "$RUNDIR/overlay.env"
! grep -q "sk-e2e-another-secret" "$RUNDIR/overlay.env"
! grep -q "OPENAI_API_KEY" "$RUNDIR/overlay.env"
! grep -q "BLOOD_DRIVE_API_KEY" "$RUNDIR/overlay.env"
grep -q "XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR" "$RUNDIR/overlay.env"
echo "daemon env hygiene ok"

echo "== annotate 2: accumulate mark + arrow + on-screen text (TTL 1200ms) =="
"$BIN" annotate --actions '[{"name":"overlay_text","x":100,"y":600,"text":"hello\nworld","color":"amber","ttl_ms":1200},{"name":"mark","x":1000,"y":300,"label":"two","color":"green"},{"name":"arrow","x":800,"y":500,"x2":1150,"y2":680,"color":"green"}]'
sleep 0.4
grim -t png "$RUNDIR/after2.png"
OVERLAY_PID2=$(ps -eo pid,args | grep "[b]d-overlay --daemon --socket $XDG_RUNTIME_DIR/blood-drive-overlay.sock" | awk '{print $1}' | head -1)
[ "$OVERLAY_PID" = "$OVERLAY_PID2" ] || { echo "overlay daemon restarted between annotate calls" >&2; exit 1; }

echo "== wait for text TTL expiry (marks remain) =="
sleep 1.2
grim -t png "$RUNDIR/after3.png"

echo "== clear =="
"$BIN" annotate --actions '[{"name":"clear"}]'
sleep 0.4
grim -t png "$RUNDIR/after_clear.png"

echo "== stop clears overlay and shuts daemon down =="
"$BIN" annotate --actions '[{"name":"mark","x":500,"y":500,"label":"stop-me","color":"red"}]'
sleep 0.3
"$BIN" stop
sleep 0.4
grim -t png "$RUNDIR/after_stop.png"
[ ! -e "$XDG_RUNTIME_DIR/blood-drive-overlay.sock" ] || { echo "overlay socket still present after stop" >&2; exit 1; }

python3 - "$RUNDIR" <<'PY'
import sys
from PIL import Image, ImageChops
import numpy as np
root = sys.argv[1]
def im(name):
    return Image.open(f"{root}/{name}").convert("RGB")
before = im("before.png")
a1 = im("after1.png")
a2 = im("after2.png")
a3 = im("after3.png")
clear = im("after_clear.png")
stopped = im("after_stop.png")

def diff_arrays(a, b):
    d = np.array(ImageChops.difference(a, b))
    return d, int((d.sum(axis=2) > 20).sum())

def region_changed(a, b, x0, y0, x1, y1):
    d, n = diff_arrays(a, b)
    sub = d[y0:y1, x0:x1]
    return int((sub.sum(axis=2) > 20).sum())

d1, n1 = diff_arrays(before, a1)
print("overlay_changed_pixels first:", n1)
assert n1 > 500, "first annotations did not draw"
d2, n2 = diff_arrays(a1, a2)
print("overlay_changed_pixels second:", n2)
assert n2 > 500, "second annotations did not draw"
# first arrow must still be present after second call and after text TTL.
assert region_changed(before, a2, 330, 280, 370, 320) > 0, "first annotation did not accumulate"
assert region_changed(before, a3, 330, 280, 370, 320) > 0, "first annotation vanished"
# second arrow must still be present after text TTL.
assert region_changed(before, a3, 955, 570, 995, 610) > 0, "second annotation vanished"
# text region changed when text was drawn, then reverted on TTL expiry.
text_a2 = region_changed(before, a2, 90, 590, 500, 700)
text_a3 = region_changed(before, a3, 90, 590, 500, 700)
print("text_region after2:", text_a2, "after3:", text_a3)
assert text_a2 > 100, "on-screen text did not draw"
assert region_changed(a2, a3, 90, 590, 500, 700) > 100, "text did not expire via TTL"
_, n3 = diff_arrays(a1, a3)
assert n3 > 100, "second annotations did not persist"
_, nclear = diff_arrays(before, clear)
print("changed vs before after clear:", nclear)
assert nclear <= 5, "clear did not clear overlay"
_, nstop = diff_arrays(before, stopped)
print("changed vs before after stop:", nstop)
assert nstop <= 5, "blood-drive stop did not clear overlay"
print("persistent overlay e2e ok")
PY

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
