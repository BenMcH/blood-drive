#!/bin/sh
# Give the active local session user access to /dev/uinput so blood-drive can
# create its virtual pointer/keyboard without running as root.
# Review before running: this allows any local session user to inject input.
set -eu
if [ "$(id -u)" -ne 0 ]; then
  echo "run with sudo: sudo $0" >&2
  exit 1
fi
RULE=/etc/udev/rules.d/99-blood-drive-uinput.rules
cat > "$RULE" <<'RULE_EOF'
KERNEL=="uinput", SUBSYSTEM=="misc", MODE="0660", GROUP="input", TAG+="uaccess"
RULE_EOF
modprobe uinput 2>/dev/null || true
udevadm control --reload-rules 2>/dev/null || true
udevadm trigger --name-match=uinput 2>/dev/null || true
echo "installed $RULE"
echo "log out and back in (or restart the desktop session) for TAG+=\"uaccess\" to take effect"
