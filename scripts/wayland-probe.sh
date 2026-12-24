#!/usr/bin/env bash
# blood-drive read-only Wayland/desktop capability probe.
#
# Prints environment facts only. It NEVER:
#   - captures the screen or touches camera/audio
#   - injects input or opens /dev/uinput / /dev/input for writing
#   - prints secrets or environment dumps
#   - modifies files or system state
#   - triggers D-Bus activation (portal is introspected only if already owned)
#
# Usage: bash scripts/wayland-probe.sh   (or ./scripts/wayland-probe.sh)
# Exit status: 0 if the probe completed (missing capabilities are reported, not fatal).

set -u

PORTAL_BUS="org.freedesktop.portal.Desktop"
PORTAL_PATH="/org/freedesktop/portal/desktop"

have() { command -v "$1" >/dev/null 2>&1; }

# Run with a timeout when coreutils timeout is available.
to() {
  local secs="$1"
  shift
  if have timeout; then
    timeout "$secs" "$@"
  else
    "$@"
  fi
}

env_line() {
  local name="$1"
  local val="${!name:-}"
  if [ -n "$val" ]; then
    printf '  %-24s %s\n' "$name" "$val"
  else
    printf '  %-24s (unset)\n' "$name"
  fi
}

cmd_line() {
  local name="$1"
  local path=""
  path="$(command -v "$name" 2>/dev/null || true)"
  if [ -n "$path" ]; then
    printf '  %-20s %s\n' "$name" "$path"
  else
    printf '  %-20s missing\n' "$name"
  fi
}

print_wayland_sockets() {
  local dir="${XDG_RUNTIME_DIR:-}"
  if [ -z "$dir" ] || [ ! -d "$dir" ]; then
    return 0
  fi
  local found=""
  found="$(find "$dir" -maxdepth 1 -type s -name 'wayland-*' 2>/dev/null | sort | tr '\n' ' ')"
  if [ -n "$found" ]; then
    printf '  %-24s %s\n' "wayland sockets" "$found"
  else
    printf '  %-24s none\n' "wayland sockets"
  fi
}

# Extract a property value from `gdbus introspect` output for an interface.
portal_prop() {
  local iface="$1"
  local prop="$2"
  local text="$3"
  printf '%s\n' "$text" | awk -v iface="$iface" -v prop="$prop" '
    $0 ~ "^  interface " iface " \\{" { inside = 1; next }
    inside && $0 ~ "^  interface " { inside = 0 }
    inside && $0 ~ ("^[[:space:]]+readonly [^ ]+ " prop " = ") {
      line = $0
      sub(/^.*= /, "", line)
      sub(/;.*$/, "", line)
      gsub(/[[:space:]]+$/, "", line)
      print line
      exit
    }
  '
}

echo "== blood-drive Linux/Wayland probe (read-only) =="

echo
echo "[session environment]"
env_line XDG_SESSION_TYPE
env_line WAYLAND_DISPLAY
env_line WAYLAND_SOCKET
env_line DISPLAY
env_line XDG_CURRENT_DESKTOP
env_line DESKTOP_SESSION
env_line XDG_RUNTIME_DIR
env_line XDG_SESSION_DESKTOP
env_line SWAYSOCK
env_line HYPRLAND_INSTANCE_SIGNATURE
if [ -n "${DBUS_SESSION_BUS_ADDRESS:-}" ]; then
  printf '  %-24s set\n' "DBUS session bus"
elif [ -n "${XDG_RUNTIME_DIR:-}" ] && [ -S "$XDG_RUNTIME_DIR/bus" ]; then
  printf '  %-24s set (XDG_RUNTIME_DIR/bus)\n' "DBUS session bus"
else
  printf '  %-24s unset\n' "DBUS session bus"
fi

if [ -n "${WAYLAND_DISPLAY:-}" ]; then
  case "$WAYLAND_DISPLAY" in
    /*) wl_path="$WAYLAND_DISPLAY" ;;
    *) wl_path="${XDG_RUNTIME_DIR:-}/$WAYLAND_DISPLAY" ;;
  esac
  if [ -S "$wl_path" ]; then
    printf '  %-24s present (%s)\n' "Wayland socket" "$wl_path"
  elif [ -e "$wl_path" ]; then
    printf '  %-24s exists but not a socket (%s)\n' "Wayland socket" "$wl_path"
  else
    printf '  %-24s missing (%s)\n' "Wayland socket" "$wl_path"
  fi
else
  printf '  %-24s not addressed (WAYLAND_DISPLAY unset)\n' "Wayland socket"
  print_wayland_sockets
fi

if [ -n "${DISPLAY:-}" ]; then
  disp_num="${DISPLAY#:}"
  disp_num="${disp_num%%.*}"
  if [ -S "/tmp/.X11-unix/X$disp_num" ]; then
    printf '  %-24s present (/tmp/.X11-unix/X%s)\n' "X11 socket" "$disp_num"
  else
    printf '  %-24s not found (/tmp/.X11-unix/X%s)\n' "X11 socket" "$disp_num"
  fi
fi

echo
echo "[commands]"
for c in grim gnome-screenshot spectacle import ffmpeg \
         ydotool wtype dotool xdotool \
         gdbus busctl swaymsg hyprctl qdbus qdbus6 \
         wlrctl wayland-info wlr-randr kscreen-doctor kdotool \
         gst-launch-1.0 gst-inspect-1.0; do
  cmd_line "$c"
done
if have python3; then
  printf '  %-20s %s (%s)\n' "python3" "$(command -v python3)" "$(to 2 python3 --version 2>/dev/null | head -n1)"
else
  printf '  %-20s missing\n' "python3"
fi

echo
echo "[xdg-desktop-portal]"
portal_owned=0
if have gdbus && { [ -n "${DBUS_SESSION_BUS_ADDRESS:-}" ] || { [ -n "${XDG_RUNTIME_DIR:-}" ] && [ -S "$XDG_RUNTIME_DIR/bus" ]; }; }; then
  has_owner="$(to 3 gdbus call --session --dest org.freedesktop.DBus \
    --object-path /org/freedesktop/DBus \
    --method org.freedesktop.DBus.NameHasOwner "$PORTAL_BUS" 2>/dev/null || true)"
  if printf '%s' "$has_owner" | grep -q 'true'; then
    portal_owned=1
    printf '  %-24s yes\n' "portal owner"
  else
    printf '  %-24s no (not running)\n' "portal owner"
  fi

  activatable="$(to 3 gdbus call --session --dest org.freedesktop.DBus \
    --object-path /org/freedesktop/DBus \
    --method org.freedesktop.DBus.ListActivatableNames 2>/dev/null || true)"
  if printf '%s' "$activatable" | grep -q "'$PORTAL_BUS'"; then
    printf '  %-24s yes\n' "portal activatable"
  else
    printf '  %-24s no (no .service file)\n' "portal activatable"
  fi

  if [ "$portal_owned" -eq 1 ]; then
    introspect="$(to 4 gdbus introspect --session --dest "$PORTAL_BUS" \
      --object-path "$PORTAL_PATH" 2>/dev/null || true)"
    if [ -n "$introspect" ]; then
      printf '  %-24s\n' "portal interfaces:"
      printf '%s\n' "$introspect" | awk '
        /^  interface / {
          line = $0
          sub(/^  interface /, "", line)
          sub(/ \{.*$/, "", line)
          print "    - " line
        }
      '
      sc_ver="$(portal_prop org.freedesktop.portal.ScreenCast version "$introspect")"
      sc_types="$(portal_prop org.freedesktop.portal.ScreenCast AvailableSourceTypes "$introspect")"
      sc_cursors="$(portal_prop org.freedesktop.portal.ScreenCast AvailableCursorModes "$introspect")"
      rd_ver="$(portal_prop org.freedesktop.portal.RemoteDesktop version "$introspect")"
      rd_types="$(portal_prop org.freedesktop.portal.RemoteDesktop AvailableDeviceTypes "$introspect")"
      [ -n "$sc_ver" ] && printf '  %-28s %s\n' "ScreenCast version" "$sc_ver"
      [ -n "$sc_types" ] && printf '  %-28s %s\n' "AvailableSourceTypes" "$sc_types"
      [ -n "$sc_cursors" ] && printf '  %-28s %s\n' "AvailableCursorModes" "$sc_cursors"
      [ -n "$rd_ver" ] && printf '  %-28s %s\n' "RemoteDesktop version" "$rd_ver"
      [ -n "$rd_types" ] && printf '  %-28s %s\n' "AvailableDeviceTypes" "$rd_types"
      if printf '%s\n' "$introspect" | grep -q 'interface org.freedesktop.portal.GlobalShortcuts'; then
        printf '  %-28s present\n' "GlobalShortcuts portal"
      else
        printf '  %-28s absent\n' "GlobalShortcuts portal"
      fi
    else
      printf '  %-24s failed (no introspection response)\n' "portal introspect"
    fi
  else
    printf '  %-24s skipped (read-only probe does not trigger activation)\n' "portal introspect"
  fi
else
  printf '  %-24s skipped (gdbus missing or no session bus)\n' "portal"
fi

echo
echo "[input devices & permissions]"
if [ -e /dev/uinput ]; then
  if have stat; then
    printf '  %-24s %s\n' "/dev/uinput" "$(stat -c '%A (%a) %U:%G' /dev/uinput 2>/dev/null || echo present)"
  else
    printf '  %-24s present\n' "/dev/uinput"
  fi
  if [ -r /dev/uinput ] && [ -w /dev/uinput ]; then
    printf '  %-24s rw by current user (%s)\n' "uinput access" "$(id -un 2>/dev/null || echo '?')"
  elif [ -r /dev/uinput ]; then
    printf '  %-24s read-only; not writable by %s\n' "uinput access" "$(id -un 2>/dev/null || echo '?')"
  else
    printf '  %-24s not accessible to %s (groups: %s)\n' "uinput access" "$(id -un 2>/dev/null || echo '?')" "$(id -nG 2>/dev/null || echo '?')"
  fi
else
  printf '  %-24s absent\n' "/dev/uinput"
fi
if [ -d /dev/input ]; then
  n_ev="$(find /dev/input -maxdepth 1 -name 'event*' 2>/dev/null | wc -l | tr -d ' ')"
  n_rd="0"
  if [ "$n_ev" -gt 0 ]; then
    n_rd="$(find /dev/input -maxdepth 1 -name 'event*' -readable 2>/dev/null | wc -l | tr -d ' ')"
  fi
  printf '  %-24s %s event devices, %s readable\n' "/dev/input" "$n_ev" "$n_rd"
else
  printf '  %-24s absent\n' "/dev/input"
fi
ydotool_sock="${YDOTOOL_SOCKET:-${XDG_RUNTIME_DIR:-}/.ydotool_socket}"
if [ -n "${YDOTOOL_SOCKET:-}" ] || [ -S "$ydotool_sock" ]; then
  if [ -S "$ydotool_sock" ]; then
    printf '  %-24s present (%s)\n' "ydotool socket" "$ydotool_sock"
  else
    printf '  %-24s configured but missing (%s)\n' "ydotool socket" "$ydotool_sock"
  fi
else
  printf '  %-24s not found (%s)\n' "ydotool socket" "$ydotool_sock"
fi
printf '  %-24s %s\n' "current user" "$(id -un 2>/dev/null || echo '?') (groups: $(id -nG 2>/dev/null || echo '?'))"

echo
echo "[python / GStreamer]"
if have python3; then
  py_out="$(to 5 python3 - 2>/dev/null <<'PY'
import sys
print("  %-24s %s" % ("python", sys.version.split()[0]))
try:
    import gi
    print("  %-24s %s" % ("PyGObject (gi)", getattr(gi, "__version__", "ok")))
except Exception as exc:
    print("  %-24s missing (%s)" % ("PyGObject (gi)", exc))
    sys.exit(0)
try:
    gi.require_version("Gio", "2.0")
    gi.require_version("GLib", "2.0")
    from gi.repository import Gio, GLib  # noqa: F401
    print("  %-24s ok" % "Gio/GLib")
except Exception as exc:
    print("  %-24s missing (%s)" % ("Gio/GLib", exc))
try:
    gi.require_version("Gst", "1.0")
    from gi.repository import Gst
    Gst.init(None)
    found = []
    missing = []
    for name in ("pipewiresrc", "videoconvert", "appsink", "pngenc"):
        if Gst.ElementFactory.find(name):
            found.append(name)
        else:
            missing.append(name)
    print("  %-24s ok" % "Gst 1.0")
    if found:
        print("  %-24s %s" % ("Gst elements present", ", ".join(found)))
    if missing:
        print("  %-24s %s" % ("Gst elements missing", ", ".join(missing)))
except Exception as exc:
    print("  %-24s missing (%s)" % ("Gst 1.0", exc))
PY
)"
  printf '%s\n' "$py_out"
  if have gst-inspect-1.0; then
    for el in pipewiresrc videoconvert appsink pngenc; do
      if to 3 gst-inspect-1.0 "$el" >/dev/null 2>&1; then
        printf '  %-24s available\n' "gst-inspect $el"
      else
        printf '  %-24s missing\n' "gst-inspect $el"
      fi
    done
  else
    printf '  %-24s missing (gst-inspect-1.0 not installed)\n' "gst-inspect-1.0"
  fi
else
  printf '  %-24s missing\n' "python3"
fi

echo
echo "[runtime files]"
pw_sock="${XDG_RUNTIME_DIR:-}/pipewire-0"
if [ -S "$pw_sock" ]; then
  printf '  %-24s present (%s)\n' "PipeWire socket" "$pw_sock"
else
  printf '  %-24s not found (%s)\n' "PipeWire socket" "$pw_sock"
fi
if [ -f /usr/share/xdg-desktop-portal/portals.conf ] || [ -d "$HOME/.config/xdg-desktop-portal" ]; then
  printf '  %-24s system portals.conf or user dir present\n' "portal config"
else
  printf '  %-24s not found (system/user config)\n' "portal config"
fi

echo
echo "== probe complete =="
exit 0
