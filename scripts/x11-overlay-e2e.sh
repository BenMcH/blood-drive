#!/bin/sh
# X11 native overlay integration smoke test under Xvfb:
#   Blood auto-start/reuse of helpers/bd-x11-overlay, mark/arrow/draw/text,
#   accumulation, TTL expiry, clear, stop, idle exit, one-shot mode,
#   Unix socket permissions/env hygiene, override-redirect/shape click-through
#   and pixel diffs captured from the Xvfb root window.
#
# Uses `import` or `ffmpeg x11grab` (or scrot) for root screenshots. Skips
# cleanly if Xvfb or a screenshot tool is unavailable.
set -eu
cd "$(dirname "$0")/.."
BIN="$PWD/blood-drive"
[ -x "$BIN" ] || { echo "build blood-drive first (BLOOD_CPU=generic blood build --release -o blood-drive)" >&2; exit 1; }

have() { command -v "$1" >/dev/null 2>&1; }

if ! have Xvfb; then
  echo "skipped (Xvfb unavailable)"
  exit 0
fi
CAPTURE_TOOL=""
if have import; then
  CAPTURE_TOOL="import"
elif have ffmpeg; then
  CAPTURE_TOOL="ffmpeg"
elif have scrot; then
  CAPTURE_TOOL="scrot"
else
  echo "skipped (screenshot tool import/ffmpeg/scrot unavailable)"
  exit 0
fi
if ! python3 -c 'import PIL, numpy' >/dev/null 2>&1; then
  echo "skipped (python3 PIL/numpy unavailable)"
  exit 0
fi
if [ ! -x helpers/bd-x11-overlay ]; then
  sh helpers/build-x11-overlay.sh
fi

RUNDIR=$(mktemp -d /tmp/bd-x11-overlay.XXXXXX)
chmod 700 "$RUNDIR"
DISP=":$((180 + $$ % 400))"
export XDG_RUNTIME_DIR="$RUNDIR"
export DISPLAY="$DISP"
export XDG_SESSION_TYPE=x11
export XDG_CURRENT_DESKTOP=x11
export BLOOD_DRIVE_REGION=0,0,800,600
unset WAYLAND_DISPLAY || true
Xvfb "$DISP" -screen 0 800x600x24 -nolisten tcp >"$RUNDIR/xvfb.log" 2>&1 &
XVFB_PID=$!
cleanup() {
  if [ -n "${OVERLAY_PID:-}" ]; then kill "$OVERLAY_PID" 2>/dev/null || true; fi
  kill "$XVFB_PID" 2>/dev/null || true
  wait "$XVFB_PID" 2>/dev/null || true
  rm -rf "$RUNDIR"
}
trap cleanup EXIT
i=0
while [ $i -lt 50 ]; do
  if python3 - "$DISP" <<'PY' >/dev/null 2>&1
import ctypes, ctypes.util, sys
X = ctypes.CDLL(ctypes.util.find_library("X11"))
X.XOpenDisplay.restype = ctypes.c_void_p
X.XOpenDisplay.argtypes = [ctypes.c_char_p]
X.XCloseDisplay.argtypes = [ctypes.c_void_p]
d = X.XOpenDisplay(sys.argv[1].encode())
if not d:
    raise SystemExit(1)
X.XCloseDisplay(d)
PY
  then break; fi
  sleep 0.1
  i=$((i + 1))
done
if [ $i -ge 50 ]; then echo "Xvfb did not start" >&2; cat "$RUNDIR/xvfb.log" >&2; exit 1; fi

capture() {
  out="$1"
  if [ "$CAPTURE_TOOL" = "import" ]; then
    import -window root "$out"
  elif [ "$CAPTURE_TOOL" = "ffmpeg" ]; then
    ffmpeg -loglevel error -f x11grab -draw_mouse 0 -video_size 800x600 -i "$DISPLAY" -frames:v 1 -y "$out"
  else
    scrot -o "$out"
  fi
}

# Choose a working capture backend for Blood's ensure_view too.
if have import; then
  : # x11-import with BLOOD_DRIVE_REGION crop
elif have ffmpeg; then
  : # ffmpeg-x11grab with BLOOD_DRIVE_REGION
else
  export BLOOD_DRIVE_CAPTURE=fake
  export BLOOD_DRIVE_FAKE_WIDTH=800
  export BLOOD_DRIVE_FAKE_HEIGHT=600
fi

# Provider keys must never reach helper daemons; set sentinels to prove it.
export OPENAI_API_KEY=sk-x11-e2e-must-not-reach-overlay
export BLOOD_DRIVE_API_KEY=sk-x11-e2e-another-secret

echo "== doctor =="
"$BIN" doctor --json > "$RUNDIR/doctor.json"
python3 - "$RUNDIR/doctor.json" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
print({k: d.get(k) for k in ("session", "capture_backend", "input_backend", "overlay_backend")})
assert d.get("session") == "x11", d
assert d.get("overlay_backend") == "x11-overlay", d
PY

# Leave a stale socket at the default X11 overlay path; the daemon must probe,
# unlink and replace it on first annotate.
python3 - "$XDG_RUNTIME_DIR/blood-drive-x11-overlay.sock" <<'PY'
import socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.bind(sys.argv[1])
s.close()
PY

capture "$RUNDIR/before.png"

echo "== annotate 1: mark + arrow (auto-start daemon, replace stale socket) =="
"$BIN" annotate --actions '[{"name":"mark","x":200,"y":150,"label":"target","color":"blue"},{"name":"arrow","x":450,"y":80,"x2":680,"y2":240,"color":"red"}]'
sleep 0.4
capture "$RUNDIR/after1.png"

SOCK="$XDG_RUNTIME_DIR/blood-drive-x11-overlay.sock"
OVERLAY_PID=$(ps -eo pid,args | grep "[b]d-x11-overlay --daemon --socket $SOCK" | awk '{print $1}' | head -1)
[ -n "$OVERLAY_PID" ] || { echo "persistent x11 overlay daemon not running" >&2; exit 1; }
echo "overlay daemon pid=$OVERLAY_PID"
[ -S "$SOCK" ] || { echo "overlay socket is not a Unix socket" >&2; exit 1; }
[ "$(stat -c '%a' "$SOCK")" = "600" ] || { echo "socket mode is not 600" >&2; exit 1; }
[ "$(stat -c '%a' "$XDG_RUNTIME_DIR")" = "700" ] || { echo "runtime dir mode is not 700" >&2; exit 1; }
tr '\0' '\n' < "/proc/$OVERLAY_PID/environ" > "$RUNDIR/overlay.env"
! grep -q "sk-x11-e2e-must-not-reach-overlay" "$RUNDIR/overlay.env"
! grep -q "sk-x11-e2e-another-secret" "$RUNDIR/overlay.env"
! grep -q "OPENAI_API_KEY" "$RUNDIR/overlay.env"
! grep -q "BLOOD_DRIVE_API_KEY" "$RUNDIR/overlay.env"
grep -q "XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR" "$RUNDIR/overlay.env"
grep -q "DISPLAY=$DISPLAY" "$RUNDIR/overlay.env"
echo "daemon env hygiene ok"

echo "== X11 window properties + empty ShapeInput (click-through) =="
python3 - <<'PY'
import ctypes, ctypes.util

X = ctypes.CDLL(ctypes.util.find_library("X11"))
Xe = ctypes.CDLL(ctypes.util.find_library("Xext"))
X.XOpenDisplay.restype = ctypes.c_void_p
X.XOpenDisplay.argtypes = [ctypes.c_char_p]
X.XDefaultRootWindow.restype = ctypes.c_ulong
X.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
X.XQueryTree.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_ulong),
                         ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.POINTER(ctypes.c_ulong)),
                         ctypes.POINTER(ctypes.c_uint)]
X.XFetchName.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(ctypes.c_char_p)]
X.XGetWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p]
Xe.XShapeGetRectangles.restype = ctypes.POINTER(ctypes.c_void_p)
Xe.XShapeGetRectangles.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_int,
                                   ctypes.POINTER(ctypes.c_int), ctypes.POINTER(ctypes.c_int)]

d = X.XOpenDisplay(None)
assert d, "cannot open DISPLAY"
root = X.XDefaultRootWindow(d)

def children(w):
    root_ret = ctypes.c_ulong()
    parent = ctypes.c_ulong()
    p = ctypes.POINTER(ctypes.c_ulong)()
    n = ctypes.c_uint()
    if not X.XQueryTree(d, w, ctypes.byref(root_ret), ctypes.byref(parent), ctypes.byref(p), ctypes.byref(n)):
        return []
    return [p[i] for i in range(n.value)]

def find_named(w):
    buf = ctypes.c_char_p()
    if X.XFetchName(d, w, ctypes.byref(buf)) and buf.value and b"blood-drive-overlay" in buf.value:
        return w
    for c in children(w):
        found = find_named(c)
        if found:
            return found
    return None

win = find_named(root)
assert win, "blood-drive-overlay window not found"
print("overlay window id:", hex(win))

class Attrs(ctypes.Structure):
    _fields_ = [
        ("x", ctypes.c_int), ("y", ctypes.c_int), ("width", ctypes.c_int), ("height", ctypes.c_int),
        ("border_width", ctypes.c_int), ("depth", ctypes.c_int), ("visual", ctypes.c_void_p),
        ("root", ctypes.c_ulong), ("class_", ctypes.c_int), ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int), ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong), ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int), ("colormap", ctypes.c_ulong), ("map_installed", ctypes.c_int),
        ("map_state", ctypes.c_int), ("all_event_masks", ctypes.c_long),
        ("your_event_mask", ctypes.c_long), ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int), ("screen", ctypes.c_void_p),
    ]

a = Attrs()
assert X.XGetWindowAttributes(d, win, ctypes.byref(a))
print("override_redirect:", a.override_redirect, "map_state:", a.map_state, "depth:", a.depth, "size:", a.width, a.height)
assert a.override_redirect == 1, "overlay window is not override-redirect"
assert a.map_state == 2, "overlay window is not viewable"
assert a.width == 800 and a.height == 600, (a.width, a.height)

def shape_count(kind):
    n = ctypes.c_int()
    order = ctypes.c_int()
    p = Xe.XShapeGetRectangles(d, win, kind, ctypes.byref(n), ctypes.byref(order))
    if p:
        X.XFree(p)
    return n.value

input_rects = shape_count(2)   # ShapeInput
bounding_rects = shape_count(0)  # ShapeBounding (shape fallback without compositor)
print("ShapeInput rects:", input_rects, "ShapeBounding rects:", bounding_rects)
assert input_rects == 0, "ShapeInput is not empty; overlay would not be click-through"
assert bounding_rects > 0, "annotation bounding shape is empty"
PY

echo "== annotate 2: accumulate mark + draw + on-screen text (TTL 1200ms) =="
"$BIN" annotate --actions '[{"name":"overlay_text","x":60,"y":400,"text":"hello\nworld","color":"amber","ttl_ms":1200},{"name":"mark","x":600,"y":450,"label":"two","color":"green"},{"name":"draw","color":"amber","points":[[60,550],[150,520],[250,550],[340,520]]}]'
sleep 0.4
capture "$RUNDIR/after2.png"
OVERLAY_PID2=$(ps -eo pid,args | grep "[b]d-x11-overlay --daemon --socket $SOCK" | awk '{print $1}' | head -1)
[ "$OVERLAY_PID" = "$OVERLAY_PID2" ] || { echo "overlay daemon restarted between annotate calls" >&2; exit 1; }

echo "== wait for text TTL expiry (marks/draw remain) =="
sleep 1.2
capture "$RUNDIR/after3.png"

echo "== clear =="
"$BIN" annotate --actions '[{"name":"clear"}]'
sleep 0.4
capture "$RUNDIR/after_clear.png"

echo "== stop clears overlay and shuts daemon down =="
"$BIN" annotate --actions '[{"name":"mark","x":400,"y":300,"label":"stop-me","color":"red"}]'
sleep 0.3
"$BIN" stop
sleep 0.4
capture "$RUNDIR/after_stop.png"
[ ! -e "$SOCK" ] || { echo "overlay socket still present after stop" >&2; exit 1; }
if ps -eo pid,args | grep -q "[b]d-x11-overlay --daemon --socket $SOCK"; then
  echo "overlay daemon still running after stop" >&2
  exit 1
fi
OVERLAY_PID=""

python3 - "$RUNDIR" <<'PY'
import sys
from PIL import Image
import numpy as np
root = sys.argv[1]

def im(name):
    return np.array(Image.open(f"{root}/{name}").convert("RGB")).astype(int)

def changed(a, b):
    d = np.abs(a - b)
    return int((d.sum(axis=2) > 20).sum())

def region_changed(a, b, x0, y0, x1, y1):
    d = np.abs(a[y0:y1, x0:x1] - b[y0:y1, x0:x1])
    return int((d.sum(axis=2) > 20).sum())

before = im("before.png")
a1 = im("after1.png")
a2 = im("after2.png")
a3 = im("after3.png")
clear = im("after_clear.png")
stopped = im("after_stop.png")

n1 = changed(before, a1)
print("overlay_changed_pixels first:", n1)
assert n1 > 500, "first annotations did not draw"
assert region_changed(before, a1, 120, 80, 280, 220) > 50, "mark did not draw"
assert region_changed(before, a1, 520, 120, 620, 200) > 20, "arrow did not draw"

n2 = changed(a1, a2)
print("overlay_changed_pixels second:", n2)
assert n2 > 500, "second annotations did not draw"
# first annotations accumulate.
assert region_changed(before, a2, 120, 80, 280, 220) > 50, "first mark did not accumulate"
assert region_changed(before, a2, 520, 120, 620, 200) > 20, "first arrow did not accumulate"
# second mark + draw.
assert region_changed(before, a2, 555, 405, 650, 495) > 50, "second mark did not draw"
assert region_changed(before, a2, 45, 505, 355, 565) > 50, "draw polyline did not draw"
# text was drawn and expired via TTL; other annotations remain.
text_a2 = region_changed(before, a2, 50, 390, 250, 480)
text_a3 = region_changed(before, a3, 50, 390, 250, 480)
print("text_region after2:", text_a2, "after3:", text_a3)
assert text_a2 > 100, "on-screen text did not draw"
assert region_changed(a2, a3, 50, 390, 250, 480) > 100, "text did not expire via TTL"
assert text_a3 <= 5, "text pixels still present after TTL"
assert region_changed(before, a3, 120, 80, 280, 220) > 50, "first mark vanished"
assert region_changed(before, a3, 520, 120, 620, 200) > 20, "first arrow vanished"
assert region_changed(before, a3, 555, 405, 650, 495) > 50, "second mark vanished"
assert region_changed(before, a3, 45, 505, 355, 565) > 50, "draw polyline vanished"

nclear = changed(before, clear)
print("changed vs before after clear:", nclear)
assert nclear <= 5, "clear did not clear overlay"
assert region_changed(before, clear, 0, 0, 800, 600) <= 5, "clear left pixels"

nstop = changed(before, stopped)
print("changed vs before after stop:", nstop)
assert nstop <= 5, "blood-drive stop did not clear overlay"
print("persistent x11 overlay e2e ok")
PY

echo "== MCP desktop_annotate/overlay_text/clear/desktop_stop on X11 =="
python3 - "$BIN" "$RUNDIR" <<'PY'
import json, os, select, shutil, subprocess, sys, time
from PIL import Image
import numpy as np
bin_path, root = sys.argv[1], sys.argv[2]
env = os.environ.copy()
proc = subprocess.Popen([bin_path, "mcp", "--allow-live"], stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
def send(obj):
    proc.stdin.write(json.dumps(obj) + "\n")
    proc.stdin.flush()
def read_resp(timeout=8.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r, _, _ = select.select([proc.stdout], [], [], 0.2)
        if r:
            line = proc.stdout.readline()
            if line:
                return json.loads(line)
    raise AssertionError("timed out waiting for MCP response")
def call_tool(i, name, args):
    send({"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}})
    resp = read_resp()
    result = resp.get("result", {})
    assert not result.get("isError"), resp
    return result
def capture(path):
    if shutil.which("import"):
        subprocess.run(["import", "-window", "root", path], check=True)
    elif shutil.which("ffmpeg"):
        subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "x11grab", "-draw_mouse", "0",
                        "-video_size", "800x600", "-i", os.environ["DISPLAY"],
                        "-frames:v", "1", "-y", path], check=True)
    else:
        subprocess.run(["scrot", "-o", path], check=True)
def arr(name):
    return np.array(Image.open(os.path.join(root, name)).convert("RGB")).astype(int)
def diff(a, b, x0=0, y0=0, x1=800, y1=600):
    d = np.abs(a[y0:y1, x0:x1] - b[y0:y1, x0:x1])
    return int((d.sum(axis=2) > 20).sum())
try:
    send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "x11-e2e", "version": "1"}}})
    init = read_resp()
    assert "result" in init, init
    before = arr("before.png")
    res = call_tool(2, "desktop_annotate", {"live": True, "actions": [
        {"name": "mark", "x": 600, "y": 450, "label": "mcp", "color": "blue"},
        {"name": "overlay_text", "x": 60, "y": 400, "text": "mcp\ntext", "color": "amber"},
    ]})
    print("mcp annotate:", res["content"][0]["text"][:120])
    time.sleep(0.4)
    capture(os.path.join(root, "mcp_after.png"))
    after = arr("mcp_after.png")
    assert diff(before, after, 555, 405, 670, 500) > 50, "MCP mark did not draw"
    assert diff(before, after, 50, 390, 260, 480) > 100, "MCP overlay_text did not draw"
    res = call_tool(3, "desktop_annotate", {"live": True, "actions": [{"name": "clear"}]})
    print("mcp clear:", res["content"][0]["text"][:120])
    time.sleep(0.4)
    capture(os.path.join(root, "mcp_clear.png"))
    clear = arr("mcp_clear.png")
    assert diff(before, clear) <= 5, "MCP clear did not clear overlay"
    res = call_tool(4, "desktop_annotate", {"live": True, "actions": [
        {"name": "mark", "x": 400, "y": 300, "label": "stop-mcp", "color": "red"}
    ]})
    time.sleep(0.3)
    res = call_tool(5, "desktop_stop", {"clear": True})
    print("mcp stop:", res["content"][0]["text"][:120])
    time.sleep(0.4)
    capture(os.path.join(root, "mcp_stop.png"))
    stopped = arr("mcp_stop.png")
    assert diff(before, stopped) <= 5, "MCP desktop_stop did not clear overlay"
finally:
    try:
        proc.stdin.close()
    except Exception:
        pass
    proc.terminate()
    try:
        proc.wait(timeout=2)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2)
PY
[ ! -e "$SOCK" ] || { echo "overlay socket still present after MCP desktop_stop" >&2; exit 1; }
if ps -eo pid,args | grep -q "[b]d-x11-overlay --daemon --socket $SOCK"; then
  echo "overlay daemon still running after MCP desktop_stop" >&2
  exit 1
fi

if [ -n "${OVERLAY_PID:-}" ]; then kill "$OVERLAY_PID" 2>/dev/null || true; fi
OVERLAY_PID=""

echo "== idle timeout exits daemon and removes socket =="
BLOOD_DRIVE_OVERLAY_IDLE_SECONDS=1 "$BIN" annotate --actions '[{"name":"mark","x":400,"y":300,"label":"idle","color":"amber"}]'
sleep 0.3
OVERLAY_PID=$(ps -eo pid,args | grep "[b]d-x11-overlay --daemon --socket $SOCK" | awk '{print $1}' | head -1)
[ -n "$OVERLAY_PID" ] || { echo "idle-test overlay daemon not running" >&2; exit 1; }
sleep 1.4
[ ! -e "$SOCK" ] || { echo "overlay socket still present after idle timeout" >&2; exit 1; }
if ps -eo pid,args | grep -q "[b]d-x11-overlay --daemon --socket $SOCK"; then
  echo "overlay daemon still running after idle timeout" >&2
  exit 1
fi
OVERLAY_PID=""
capture "$RUNDIR/after_idle.png"
python3 - "$RUNDIR" <<'PY'
import sys
from PIL import Image
import numpy as np
root = sys.argv[1]
before = np.array(Image.open(f"{root}/before.png").convert("RGB")).astype(int)
idle = np.array(Image.open(f"{root}/after_idle.png").convert("RGB")).astype(int)
n = int(((np.abs(before - idle).sum(axis=2)) > 20).sum())
print("changed vs before after idle exit:", n)
assert n <= 5, "idle-exited overlay did not disappear"
PY

echo "== one-shot compatibility mode (--cmd + --file + --linger-ms) =="
printf 'arrow 200 800 800 800 red\n' > "$RUNDIR/oneshot.txt"
helpers/bd-x11-overlay --cmd "mark 500 500 blue oneshot" --file "$RUNDIR/oneshot.txt" --linger-ms 900 &
ONESHOT_PID=$!
sleep 0.35
capture "$RUNDIR/oneshot.png"
python3 - "$RUNDIR" <<'PY'
import sys
from PIL import Image
import numpy as np
root = sys.argv[1]
before = np.array(Image.open(f"{root}/before.png").convert("RGB")).astype(int)
one = np.array(Image.open(f"{root}/oneshot.png").convert("RGB")).astype(int)
def region(a, b, x0, y0, x1, y1):
    d = np.abs(a[y0:y1, x0:x1] - b[y0:y1, x0:x1])
    return int((d.sum(axis=2) > 20).sum())
mark = region(before, one, 350, 250, 450, 350)
arrow = region(before, one, 150, 450, 660, 510)
print("one-shot mark region:", mark, "arrow region:", arrow)
assert mark > 20, "one-shot --cmd mark did not draw"
assert arrow > 20, "one-shot --file arrow did not draw"
PY
wait "$ONESHOT_PID" || { echo "one-shot helper exited non-zero" >&2; exit 1; }
sleep 0.2
capture "$RUNDIR/after_oneshot.png"
python3 - "$RUNDIR" <<'PY'
import sys
from PIL import Image
import numpy as np
root = sys.argv[1]
before = np.array(Image.open(f"{root}/before.png").convert("RGB")).astype(int)
after = np.array(Image.open(f"{root}/after_oneshot.png").convert("RGB")).astype(int)
n = int(((np.abs(before - after).sum(axis=2)) > 20).sum())
print("changed vs before after one-shot exit:", n)
assert n <= 5, "one-shot overlay did not disappear on exit"
PY

echo "== forced ARGB visual path through Blood (window rendering; compositor alpha unverified) =="
BLOOD_DRIVE_X11_OVERLAY_MODE=argb "$BIN" annotate --actions '[{"name":"mark","x":400,"y":300,"label":"argb","color":"blue"}]'
sleep 0.4
ARGB_PID=$(ps -eo pid,args | grep "[b]d-x11-overlay --daemon --socket $SOCK" | awk '{print $1}' | head -1)
[ -n "$ARGB_PID" ] || { echo "forced-ARGB overlay daemon not running" >&2; exit 1; }
tr '\0' '\n' < "/proc/$ARGB_PID/environ" | grep -q "BLOOD_DRIVE_X11_OVERLAY_MODE=argb" || {
  echo "BLOOD_DRIVE_X11_OVERLAY_MODE was not passed to the helper" >&2
  exit 1
}
capture "$RUNDIR/argb.png"
python3 - "$RUNDIR" <<'PY'
import sys
from PIL import Image
import numpy as np
root = sys.argv[1]
before = np.array(Image.open(f"{root}/before.png").convert("RGB")).astype(int)
argb = np.array(Image.open(f"{root}/argb.png").convert("RGB")).astype(int)
d = np.abs(before[240:360, 340:500] - argb[240:360, 340:500])
n = int((d.sum(axis=2) > 20).sum())
print("forced ARGB mark region:", n)
assert n > 20, "forced ARGB visual path did not draw"
PY
"$BIN" stop
sleep 0.4
capture "$RUNDIR/after_argb.png"
python3 - "$RUNDIR" <<'PY'
import sys
from PIL import Image
import numpy as np
root = sys.argv[1]
before = np.array(Image.open(f"{root}/before.png").convert("RGB")).astype(int)
after = np.array(Image.open(f"{root}/after_argb.png").convert("RGB")).astype(int)
n = int(((np.abs(before - after).sum(axis=2)) > 20).sum())
print("changed vs before after forced ARGB stop:", n)
assert n <= 5, "forced ARGB overlay did not disappear after stop"
PY
OVERLAY_PID=""

echo "OK"
