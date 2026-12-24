#!/bin/sh
# End-to-end agent test against a local mock provider with the fake desktop.
set -eu
cd "$(dirname "$0")/.."
[ -x ./blood-drive ] || { echo "build first: BLOOD_CPU=generic blood build --release -o blood-drive" >&2; exit 1; }
PORT=${PORT:-18089}
rm -f /tmp/mock_provider.log
python3 scripts/mock_provider.py "$PORT" chat >/tmp/mock-provider.out 2>&1 &
MPID=$!
trap 'kill $MPID 2>/dev/null || true' EXIT
sleep 0.4
BLOOD_DRIVE_PLATFORM=fake \
BLOOD_DRIVE_PROVIDER=custom \
BLOOD_DRIVE_BASE_URL="http://127.0.0.1:$PORT/v1" \
BLOOD_DRIVE_MODEL=mock-vision \
BLOOD_DRIVE_API_KEY=test-key \
BLOOD_DRIVE_PROTOCOL=chat \
./blood-drive agent "click the center button" --approval auto --max-steps 3
