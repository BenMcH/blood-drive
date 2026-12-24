#!/bin/sh
# Emergency-stop integration tests:
#   1. `blood-drive stop` interrupts a running fake agent loop and clears the
#      overlay/stop marker path.
#   2. A running MCP server polls the stop flag and rejects live actions.
#   3. Optional X11 double-Esc helper (Xvfb + xdotool) invokes `<bin> stop`.
set -eu
cd "$(dirname "$0")/.."
BIN="$PWD/blood-drive"
[ -x "$BIN" ] || { echo "build blood-drive first (BLOOD_CPU=generic blood build --release -o blood-drive)" >&2; exit 1; }

RUNDIR=$(mktemp -d /tmp/bd-stop.XXXXXX)
chmod 700 "$RUNDIR"
PORT=${PORT:-18091}
MPID=""
APID=""
XVFB=""
cleanup() {
  [ -n "$APID" ] && kill "$APID" 2>/dev/null || true
  [ -n "$MPID" ] && kill "$MPID" 2>/dev/null || true
  [ -n "$XVFB" ] && kill "$XVFB" 2>/dev/null || true
  rm -rf "$RUNDIR"
}
trap cleanup EXIT

python3 scripts/mock_provider.py "$PORT" wait >"$RUNDIR/mock.log" 2>&1 &
MPID=$!
i=0
while [ $i -lt 50 ]; do
  python3 - "$PORT" <<'PY' && break || true
import socket, sys
s = socket.socket()
s.settimeout(0.2)
try:
    s.connect(("127.0.0.1", int(sys.argv[1])))
except OSError:
    raise SystemExit(1)
finally:
    s.close()
PY
  sleep 0.1
  i=$((i + 1))
done

echo "== blood-drive stop interrupts a fake agent loop =="
export XDG_RUNTIME_DIR="$RUNDIR/agent"
mkdir -p "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR"
BLOOD_DRIVE_PLATFORM=fake \
BLOOD_DRIVE_PROVIDER=custom \
BLOOD_DRIVE_BASE_URL="http://127.0.0.1:$PORT/v1" \
BLOOD_DRIVE_MODEL=mock-vision \
BLOOD_DRIVE_API_KEY=test-key \
BLOOD_DRIVE_PROTOCOL=chat \
BLOOD_DRIVE_OVERLAY=fake \
  "$BIN" agent "wait forever" --approval auto --max-steps 5 >"$RUNDIR/agent.log" 2>&1 &
APID=$!
i=0
while [ $i -lt 100 ]; do
  grep -q "\[step 1\]" "$RUNDIR/agent.log" 2>/dev/null && break
  sleep 0.05
  i=$((i + 1))
done
grep -q "\[step 1\]" "$RUNDIR/agent.log" || { echo "agent did not reach its first step"; cat "$RUNDIR/agent.log"; exit 1; }
"$BIN" stop >/dev/null
set +e
wait "$APID"
CODE=$?
set -e
APID=""
echo "agent exit code: $CODE"
[ "$CODE" -eq 130 ] || { echo "expected agent exit 130, got $CODE"; cat "$RUNDIR/agent.log"; exit 1; }
grep -q "stopped: emergency stop requested" "$RUNDIR/agent.log" || { cat "$RUNDIR/agent.log"; exit 1; }
[ -e "$XDG_RUNTIME_DIR/blood-drive-stop" ] || { echo "stop marker was not written"; exit 1; }
echo "agent log:"
sed 's/^/  /' "$RUNDIR/agent.log"

echo "== MCP handler polls the stop flag =="
python3 - "$BIN" "$RUNDIR/mcp" <<'PY'
import json, os, subprocess, sys, time, select
bin_path, runtime = sys.argv[1], sys.argv[2]
os.makedirs(runtime, mode=0o700, exist_ok=True)
env = os.environ.copy()
env["XDG_RUNTIME_DIR"] = runtime
env["BLOOD_DRIVE_PLATFORM"] = "fake"
env["BLOOD_DRIVE_CAPTURE"] = "fake"
env["BLOOD_DRIVE_INPUT"] = "fake"
env["BLOOD_DRIVE_OVERLAY"] = "fake"
proc = subprocess.Popen([bin_path, "mcp", "--allow-live"], stdin=subprocess.PIPE,
                        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
def send(obj):
    proc.stdin.write(json.dumps(obj) + "\n")
    proc.stdin.flush()
def read_resp(timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r, _, _ = select.select([proc.stdout], [], [], 0.2)
        if r:
            line = proc.stdout.readline()
            if line:
                return json.loads(line)
    raise AssertionError("timed out waiting for MCP response")
try:
    send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "stop-e2e", "version": "1"}}})
    init = read_resp()
    assert "result" in init, init
    r = subprocess.run([bin_path, "stop"], env=env, capture_output=True, text=True)
    assert r.returncode == 0, (r.returncode, r.stdout, r.stderr)
    send({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "desktop_act", "arguments": {"live": True, "actions": [{"name": "click", "x": 10, "y": 10}]}}})
    resp = read_resp()
    result = resp.get("result", {})
    assert result.get("isError") is True, resp
    text = result["content"][0]["text"]
    assert "stopped by emergency stop" in text, text
    print("mcp stop gate ok:", text)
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

echo "== optional X11 double-Esc helper =="
if command -v Xvfb >/dev/null 2>&1 && command -v xdotool >/dev/null 2>&1 && { [ -x helpers/bd-x11-stop ] || sh helpers/build-x11-stop.sh >/dev/null 2>&1; }; then
  XDISP=":$((90 + $$ % 100))"
  Xvfb "$XDISP" -screen 0 800x600x24 >"$RUNDIR/xvfb.log" 2>&1 &
  XVFB=$!
  sleep 0.5
  cat > "$RUNDIR/fake-bin" <<'EOS'
#!/bin/sh
echo "$1" >> "$FAKE_STOP_LOG"
EOS
  chmod +x "$RUNDIR/fake-bin"
  export DISPLAY="$XDISP"
  export FAKE_STOP_LOG="$RUNDIR/x11-stop.log"
  helpers/bd-x11-stop --bin "$RUNDIR/fake-bin" --window-ms 1000 --once >"$RUNDIR/x11.out" 2>"$RUNDIR/x11.err" &
  HPID=$!
  sleep 0.4
  xdotool key Escape
  sleep 0.2
  xdotool key Escape
  wait "$HPID" || true
  sleep 0.2
  kill "$XVFB" 2>/dev/null || true
  wait "$XVFB" 2>/dev/null || true
  XVFB=""
  [ -f "$RUNDIR/x11-stop.log" ] || { echo "X11 double-Esc did not trigger stop"; cat "$RUNDIR/x11.err"; exit 1; }
  grep -q "^stop$" "$RUNDIR/x11-stop.log" || { cat "$RUNDIR/x11-stop.log"; exit 1; }
  echo "x11 stop helper ok"
else
  echo "skipped (Xvfb/xdotool/libX11 build unavailable)"
fi
echo "OK"
