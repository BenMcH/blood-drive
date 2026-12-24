#!/bin/sh
# End-to-end live/realtime text-mode test against a local mock WebSocket
# server with the fake desktop. Verifies session.update/tool schema, frame
# tagging, prompt + response flow, tool execution, stale frameId rejection,
# default dry-run, and EOF shutdown. No real OpenAI key or network is used.
set -eu
cd "$(dirname "$0")/.."
BIN="$PWD/blood-drive"
[ -x "$BIN" ] || { echo "build first: BLOOD_CPU=generic blood build --release -o blood-drive" >&2; exit 1; }
RUNDIR=$(mktemp -d /tmp/bd-live-e2e.XXXXXX)
PIDS=""
cleanup() {
  for p in $PIDS; do kill "$p" 2>/dev/null || true; done
  rm -rf "$RUNDIR"
}
trap cleanup EXIT INT TERM

PORT_BASE=${PORT_BASE:-18290}

run_case() {
  name="$1"
  port="$2"
  shift 2
  log="$RUNDIR/$name.server.log"
  cout="$RUNDIR/$name.client.log"
  python3 scripts/mock_realtime.py "$port" "$name" "$log" >"$RUNDIR/$name.server.out" 2>&1 &
  spid=$!
  PIDS="$PIDS $spid"
  sleep 0.3
  set +e
  case "$name" in
    stale)
      (sleep 1.0; printf 'click the center\n') | \
        env BLOOD_DRIVE_PLATFORM=fake \
            BLOOD_DRIVE_FAKE_VARY=1 \
            BLOOD_DRIVE_LIVE_URL="ws://127.0.0.1:$port/v1/realtime" \
            BLOOD_DRIVE_LIVE_API_KEY=live-test-key \
            timeout 25 "$BIN" live "$@" >"$cout" 2>&1
      rc=$?
      ;;
    *)
      printf 'click the center\n' | \
        env BLOOD_DRIVE_PLATFORM=fake \
            BLOOD_DRIVE_LIVE_URL="ws://127.0.0.1:$port/v1/realtime" \
            BLOOD_DRIVE_LIVE_API_KEY=live-test-key \
            timeout 25 "$BIN" live "$@" >"$cout" 2>&1
      rc=$?
      ;;
  esac
  set -e
  wait "$spid" || { echo "FAIL $name: mock server failed" >&2; cat "$RUNDIR/$name.server.out" >&2; exit 1; }
  if [ "$rc" -ne 0 ]; then
    echo "FAIL $name: client exit code $rc" >&2
    cat "$cout" >&2
    cat "$log" >&2
    exit 1
  fi
  grep -q 'RESULT OK' "$log" || { echo "FAIL $name: mock server result not OK" >&2; cat "$log" >&2; exit 1; }
  grep -q 'SESSION_UPDATE tools=\['"'"'propose_desktop_actions'"'"'\]' "$log" || { echo "FAIL $name: session.update not verified" >&2; cat "$log" >&2; exit 1; }
  grep -q 'FRAME frameId=' "$log" || { echo "FAIL $name: no tagged frame received" >&2; cat "$log" >&2; exit 1; }
  grep -q 'PROMPT frameId=' "$log" || { echo "FAIL $name: prompt did not attach frame" >&2; cat "$log" >&2; exit 1; }
  grep -q 'HANDSHAKE GET /v1/realtime?model=' "$log" || { echo "FAIL $name: endpoint/model not requested" >&2; cat "$log" >&2; exit 1; }
  grep -q 'session ready' "$cout" || { echo "FAIL $name: no session ready log" >&2; cat "$cout" >&2; exit 1; }
  grep -q 'stopped; overlay cleared' "$cout" || { echo "FAIL $name: no clean shutdown log" >&2; cat "$cout" >&2; exit 1; }
  echo "ok $name"
}

# 1) --live --approval auto: tool call executes through the fake desktop.
run_case happy "$((PORT_BASE + 1))" --live --approval auto
grep -q 'FUNCTION_OUTPUT output=.*"status": "executed"' "$RUNDIR/happy.server.log"
grep -q 'executed/ok executed=true count=1' "$RUNDIR/happy.client.log"
grep -q 'stdin closed; ending session' "$RUNDIR/happy.client.log"

# 2) stale frameId is rejected and reported back to the model.
run_case stale "$((PORT_BASE + 2))" --live --approval auto --max-fps 5 --idle-ms 100
grep -q 'STALE_REJECTED_OK' "$RUNDIR/stale.server.log"
grep -q 'rejected/stale_frame executed=false count=0' "$RUNDIR/stale.client.log"

# 3) default (no --live) is dry-run: validates but does not execute.
run_case dryrun "$((PORT_BASE + 3))"
grep -q 'DRYRUN_OK' "$RUNDIR/dryrun.server.log"
grep -q 'dry-run/dry_run executed=false count=0' "$RUNDIR/dryrun.client.log"

echo "live e2e OK"
