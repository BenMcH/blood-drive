#!/bin/sh
# Portal bridge verification: pure Python unit tests, fake D-Bus portal
# protocol tests, and blood-drive CLI input/screenshot integration.
# Runs entirely under dbus-run-session; no real desktop or GPU needed.
set -eu
cd "$(dirname "$0")/.."
BIN="${BLOOD_DRIVE_BIN:-$PWD/blood-drive}"
[ -x "$BIN" ] || { echo "build blood-drive first (BLOOD_CPU=generic blood build --release -o blood-drive)" >&2; exit 1; }
for t in python3 dbus-run-session; do command -v "$t" >/dev/null || { echo "$t is required" >&2; exit 1; }; done
python3 -c 'import gi; gi.require_version("Gio", "2.0"); gi.require_version("GLib", "2.0")' 2>/dev/null || { echo "python3-gi (Gio/GLib) is required" >&2; exit 1; }

echo "== python compile + unit tests =="
python3 -m py_compile helpers/portal_bridge.py tests/fake_portal.py tests/test_portal_bridge.py tests/test_portal_fake.py
python3 tests/test_portal_bridge.py >/tmp/bd-portal-unit.out 2>&1 || { cat /tmp/bd-portal-unit.out; exit 1; }
tail -3 /tmp/bd-portal-unit.out

echo "== fake D-Bus portal helper protocol =="
dbus-run-session -- python3 tests/test_portal_fake.py >/tmp/bd-portal-fake.out 2>&1 || { cat /tmp/bd-portal-fake.out; exit 1; }
tail -3 /tmp/bd-portal-fake.out

echo "== blood-drive CLI portal input (one persistent daemon session) =="
export BIN
dbus-run-session -- bash -euo pipefail -c '
  RUNDIR="$(mktemp -d /tmp/bd-portal-e2e.XXXXXX)"
  export XDG_RUNTIME_DIR="$RUNDIR/run"
  export HOME="$RUNDIR/home"
  mkdir -p "$XDG_RUNTIME_DIR" "$HOME"
  chmod 700 "$XDG_RUNTIME_DIR"
  export FAKE_PORTAL_LOG="$RUNDIR/fake.log"
  export FAKE_PORTAL_SCREENSHOT_PATH="$RUNDIR/shot.png"
  export XDG_SESSION_TYPE=wayland
  export XDG_CURRENT_DESKTOP=sway
  export WAYLAND_DISPLAY=wayland-test
  export BLOOD_DRIVE_CAPTURE=fake
  export OPENAI_API_KEY=sk-secret-must-not-reach-helper
  export BLOOD_DRIVE_API_KEY=sk-another-secret
  cleanup() {
    [ -n "${DAEMON_PID:-}" ] && kill "$DAEMON_PID" 2>/dev/null || true
    [ -n "${FPID:-}" ] && kill "$FPID" 2>/dev/null || true
    rm -rf "$RUNDIR"
  }
  trap cleanup EXIT
  python3 tests/fake_portal.py >"$RUNDIR/fake.out" 2>"$RUNDIR/fake.err" &
  FPID=$!
  sleep 0.6
  python3 - "$FAKE_PORTAL_SCREENSHOT_PATH" <<"PY"
import base64, sys
data = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQABpfZFQAAAAABJRU5ErkJggg==")
open(sys.argv[1], "wb").write(data)
PY
  echo "-- doctor (Wayland ladder should pick portal input) --"
  "$BIN" doctor | tee "$RUNDIR/doctor.txt"
  grep -q "input backend: portal" "$RUNDIR/doctor.txt"
  echo "-- actions across separate CLI processes --"
  "$BIN" move 640 360
  "$BIN" click 320 180 --right
  "$BIN" click 100 100 --count 2
  "$BIN" type "Hi!"
  "$BIN" key "ctrl+l"
  "$BIN" scroll 0 -2
  "$BIN" drag 10 10 200 120
  echo "-- screenshot via portal helper --"
  python3 - "$FAKE_PORTAL_SCREENSHOT_PATH" <<"PY"
import base64, sys
open(sys.argv[1], "wb").write(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQABpfZFQAAAAABJRU5ErkJggg=="))
PY
  BLOOD_DRIVE_CAPTURE=portal-screenshot "$BIN" observe --out "$RUNDIR/observe-shot.png" > "$RUNDIR/observe-shot.json"
  python3 - "$RUNDIR/observe-shot.json" <<"PY"
import base64, json, sys
d = json.load(open(sys.argv[1]))
assert d["backend"] == "portal-screenshot", d
assert base64.b64decode(d["png_base64"]).startswith(b"\x89PNG")
print("portal-screenshot observe ok:", d["width"], d["height"], d["backend"])
PY
  echo "-- portal-stream without PipeWire fd reports clear capability error --"
  if BLOOD_DRIVE_CAPTURE=portal-stream "$BIN" observe >"$RUNDIR/stream.out" 2>"$RUNDIR/stream.err"; then
    echo "expected portal-stream to fail when OpenPipeWireRemote is unsupported" >&2
    exit 1
  fi
  grep -q "capture_unavailable" "$RUNDIR/stream.err"
  echo "portal-stream error: $(head -1 "$RUNDIR/stream.err")"
  echo "-- persistent session accounting --"
  python3 - "$FAKE_PORTAL_LOG" <<"PY"
import json, sys
rows = [json.loads(line) for line in open(sys.argv[1]) if line.strip()]
methods = [r["method"].split(".")[-1] for r in rows]
assert methods.count("CreateSession") == 1, (methods.count("CreateSession"), methods)
for need in ("SelectDevices", "SelectSources", "Start", "NotifyPointerMotionAbsolute",
             "NotifyPointerButton", "NotifyPointerAxisDiscrete", "NotifyKeyboardKeycode"):
    assert need in methods, need
print("fake portal calls:", len(rows), "CreateSession:", methods.count("CreateSession"),
      "motion:", methods.count("NotifyPointerMotionAbsolute"),
      "buttons:", methods.count("NotifyPointerButton"),
      "keys:", methods.count("NotifyKeyboardKeycode"))
PY
  echo "-- helper daemon environment contains no provider secrets --"
  DAEMON_PID="$(pgrep -f "portal_bridge.py daemon --socket $XDG_RUNTIME_DIR/blood-drive-portal.sock" | head -1)"
  [ -n "$DAEMON_PID" ]
  tr "\0" "\n" < "/proc/$DAEMON_PID/environ" > "$RUNDIR/daemon.env"
  cat "$RUNDIR/daemon.env" | sort | sed "s/^/  env: /"
  ! grep -q "sk-secret-must-not-reach-helper" "$RUNDIR/daemon.env"
  ! grep -q "sk-another-secret" "$RUNDIR/daemon.env"
  ! grep -q "OPENAI_API_KEY" "$RUNDIR/daemon.env"
  ! grep -q "BLOOD_DRIVE_API_KEY" "$RUNDIR/daemon.env"
  grep -q "PYTHONUNBUFFERED=1" "$RUNDIR/daemon.env"
  grep -q "XDG_RUNTIME_DIR=$XDG_RUNTIME_DIR" "$RUNDIR/daemon.env"
  grep -q "DBUS_SESSION_BUS_ADDRESS=" "$RUNDIR/daemon.env"
  grep -q "PATH=" "$RUNDIR/daemon.env"
  echo "-- clean shutdown --"
  python3 - "$XDG_RUNTIME_DIR/blood-drive-portal.sock" <<"PY"
import socket, sys
s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
s.connect(sys.argv[1])
s.sendall(b"{\"cmd\":\"shutdown\"}\n")
print(s.recv(4096).decode().strip())
s.close()
PY
  sleep 0.3
  [ ! -e "$XDG_RUNTIME_DIR/blood-drive-portal.sock" ]
  echo "fake portal stderr: $(cat "$RUNDIR/fake.err")"
'
echo "OK"
