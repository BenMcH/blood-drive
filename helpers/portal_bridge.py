#!/usr/bin/env python3
"""xdg-desktop-portal bridge for blood-drive.

Modes:
  screenshot                 one-shot Screenshot portal (raw PNG to stdout)
  probe                      one-shot capability JSON to stdout
  serve                      stdio JSON-lines RPC (persistent helper session)
  daemon --socket PATH       Unix-socket JSON-lines daemon (one portal session
                             survives across separate blood-drive CLI runs)

The JSON-lines protocol is documented in docs/PORTAL_BRIDGE.md. stdout is
protocol-clean; diagnostics go to stderr. Frames are base64 PNG in JSON.

Requires python3-gi (Gio/GLib) and a running xdg-desktop-portal on the session
bus. PipeWire live frames additionally need GStreamer 1.0 with pipewiresrc,
videoconvert, appsink and pngenc (or GdkPixbuf for PNG encoding).
"""
import base64
import json
import os
import random
import select
import signal
import socket
import struct
import sys
import time
import urllib.parse

VERSION = "0.2.0"
PROTOCOL = 1

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
IFACE_SCREENCAST = "org.freedesktop.portal.ScreenCast"
IFACE_REMOTEDESKTOP = "org.freedesktop.portal.RemoteDesktop"
IFACE_SESSION = "org.freedesktop.portal.Session"
IFACE_REQUEST = "org.freedesktop.portal.Request"
IFACE_SCREENSHOT = "org.freedesktop.portal.Screenshot"

DEVICE_KEYBOARD = 1
DEVICE_POINTER = 2
DEVICE_TOUCHSCREEN = 4
SOURCE_MONITOR = 1
SOURCE_WINDOW = 2
SOURCE_VIRTUAL = 4

BUTTON_CODES = {"left": 272, "right": 273, "middle": 274}

# US-QWERTY evdev keycodes: char -> (KEY_*, needs_shift)
CHAR_KEYCODES = {}
for _ch, _code in (
    ("1", 2), ("2", 3), ("3", 4), ("4", 5), ("5", 6), ("6", 7),
    ("7", 8), ("8", 9), ("9", 10), ("0", 11), ("-", 12), ("=", 13),
):
    CHAR_KEYCODES[_ch] = (_code, False)
for _ch, _code in zip("qwertyuiop", (16, 17, 18, 19, 20, 21, 22, 23, 24, 25)):
    CHAR_KEYCODES[_ch] = (_code, False)
    CHAR_KEYCODES[_ch.upper()] = (_code, True)
for _ch, _code in zip("asdfghjkl", (30, 31, 32, 33, 34, 35, 36, 37, 38)):
    CHAR_KEYCODES[_ch] = (_code, False)
    CHAR_KEYCODES[_ch.upper()] = (_code, True)
for _ch, _code in zip("zxcvbnm", (44, 45, 46, 47, 48, 49, 50)):
    CHAR_KEYCODES[_ch] = (_code, False)
    CHAR_KEYCODES[_ch.upper()] = (_code, True)
for _ch, _code in (
    ("[", 26), ("]", 27), ("\\", 43), (";", 39), ("'", 40), ("`", 41),
    (",", 51), (".", 52), ("/", 53),
):
    CHAR_KEYCODES[_ch] = (_code, False)
for _ch, (_base, _code) in (
    ("!", ("1", 2)), ("@", ("2", 3)), ("#", ("3", 4)), ("$", ("4", 5)),
    ("%", ("5", 6)), ("^", ("6", 7)), ("&", ("7", 8)), ("*", ("8", 9)),
    ("(", ("9", 10)), (")", ("0", 11)), ("_", ("-", 12)), ("+", ("=", 13)),
    ("{", ("[", 26)), ("}", ("]", 27)), ("|", ("\\", 43)), (":", (";", 39)),
    ('"', ("'", 40)), ("~", ("`", 41)), ("<", (",", 51)), (">", (".", 52)),
    ("?", ("/", 53)),
):
    CHAR_KEYCODES[_ch] = (_code, True)
CHAR_KEYCODES[" "] = (57, False)
CHAR_KEYCODES["\n"] = (28, False)
CHAR_KEYCODES["\r"] = (28, False)
CHAR_KEYCODES["\t"] = (15, False)

NAMED_KEYS = {
    "enter": 28, "return": 28, "tab": 15, "space": 57,
    "esc": 1, "escape": 1, "backspace": 14, "delete": 111, "del": 111,
    "insert": 110, "ins": 110, "home": 102, "end": 107,
    "pageup": 104, "pgup": 104, "prior": 104,
    "pagedown": 109, "pgdn": 109, "next": 109,
    "up": 103, "down": 108, "left": 105, "right": 106,
    "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63, "f6": 64,
    "f7": 65, "f8": 66, "f9": 67, "f10": 68, "f11": 87, "f12": 88,
    "plus": 13, "minus": 12, "comma": 51, "period": 52, "dot": 52,
    "slash": 53, "backslash": 43, "semicolon": 39, "apostrophe": 40,
    "quote": 40, "grave": 41, "backtick": 41,
    "leftbracket": 26, "bracketleft": 26, "rightbracket": 27,
    "bracketright": 27, "capslock": 58, "printscreen": 99,
    "pause": 119, "menu": 127,
    # Modifier names used as standalone key in a combo's final part.
    "ctrl": 29, "control": 29, "primary": 29, "shift": 42,
    "alt": 56, "option": 56, "meta": 125, "super": 125,
    "cmd": 125, "command": 125, "win": 125, "logo": 125,
}

MODIFIER_ALIASES = {
    "ctrl": "ctrl", "control": "ctrl", "primary": "ctrl",
    "shift": "shift", "alt": "alt", "option": "alt",
    "meta": "super", "cmd": "super", "command": "super",
    "super": "super", "win": "super", "logo": "super",
}
MODIFIER_KEYCODES = {"ctrl": 29, "shift": 42, "alt": 56, "super": 125}


class BridgeError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def _clamp_int(value, lo, hi):
    try:
        n = int(value)
    except (TypeError, ValueError):
        n = lo
    return max(lo, min(hi, n))


def _sign(v):
    return 1 if v > 0 else (-1 if v < 0 else 0)


def scroll_steps(delta):
    """Map a signed scroll delta (wheel notches or pixels) to discrete steps."""
    try:
        d = float(delta)
    except (TypeError, ValueError):
        return 0
    if d == 0.0:
        return 0
    return _sign(d) * max(1, int(round(abs(d))))


def axis_pixels(delta):
    """Approximate continuous portal axis units for a discrete delta."""
    steps = scroll_steps(delta)
    return float(steps * 15)


def keysym_for_char(ch):
    cp = ord(ch)
    if cp <= 0:
        raise ValueError("NUL cannot be typed")
    if 0x20 <= cp <= 0x7E or 0xA0 <= cp <= 0xFF:
        return cp
    if 0xD800 <= cp <= 0xDFFF:
        raise ValueError("surrogate code point cannot be typed")
    return 0x01000000 | cp


def named_keycode(name):
    return NAMED_KEYS.get(name.strip().lower())


def char_key_plan(ch):
    """Return ('keycode', code, shift) or ('keysym', keysym, False)."""
    if ch in CHAR_KEYCODES:
        code, shift = CHAR_KEYCODES[ch]
        return ("keycode", code, shift)
    return ("keysym", keysym_for_char(ch), False)


def text_plan(text):
    if "\x00" in text:
        raise ValueError("text contains NUL")
    return [char_key_plan(ch) for ch in text]


def combo_plan(combo):
    """Parse 'ctrl+shift+c' into (modifier names, key plan)."""
    raw = str(combo).strip()
    if not raw:
        raise ValueError("empty key combo")
    if raw.endswith("+"):
        # A trailing '+' denotes the literal plus key: "ctrl++", "shift++".
        mods_raw = [p.strip() for p in raw[:-1].split("+")]
        parts = [p for p in mods_raw if p] + ["+"]
    else:
        parts = [p.strip() for p in raw.split("+")]
    if not parts or all(not p for p in parts):
        raise ValueError("empty key combo")
    mods = []
    key_part = None
    for part in parts:
        if not part:
            raise ValueError("empty token in combo: %s" % combo)
        if key_part is None and part.lower() in MODIFIER_ALIASES and part != parts[-1]:
            mod = MODIFIER_ALIASES[part.lower()]
            if mod not in mods:
                mods.append(mod)
        elif key_part is None and part.lower() in NAMED_KEYS and len(part) > 1:
            key_part = part
        else:
            if key_part is not None:
                raise ValueError("multiple keys in combo: %s" % combo)
            key_part = part
    if key_part is None:
        raise ValueError("combo has no key: %s" % combo)
    if len(key_part) == 1:
        plan = char_key_plan(key_part)
        if plan[0] == "keycode" and plan[2] and "shift" not in mods:
            mods.append("shift")
        return mods, ("keycode", plan[1], False) if plan[0] == "keycode" else plan
    code = named_keycode(key_part)
    if code is None:
        # Allow a trailing modifier token as the key (e.g. "ctrl+shift").
        mod = MODIFIER_ALIASES.get(key_part.lower())
        if mod is not None and mod not in mods:
            mods.append(mod)
            code = MODIFIER_KEYCODES[mod]
        else:
            raise ValueError("unsupported key: %s" % key_part)
    return mods, ("keycode", code, False)


def button_code(value):
    if isinstance(value, int):
        if value in (272, 273, 274):
            return value
        raise ValueError("unsupported pointer button code: %s" % value)
    name = str(value).strip().lower()
    if name in BUTTON_CODES:
        return BUTTON_CODES[name]
    if name.isdigit():
        code = int(name)
        if code in (272, 273, 274):
            return code
    raise ValueError("unsupported pointer button: %s" % value)


def map_frame_to_stream(x, y, view_x, view_y, view_w, view_h, stream_w, stream_h):
    """Map a view/frame pixel coordinate into the selected stream's logical space."""
    if view_w <= 0 or view_h <= 0 or stream_w <= 0 or stream_h <= 0:
        raise BridgeError("invalid_geometry", "view and stream dimensions must be positive")
    fx = float(x) - float(view_x)
    fy = float(y) - float(view_y)
    if fx < 0.0 or fy < 0.0 or fx >= float(view_w) or fy >= float(view_h):
        raise BridgeError("out_of_bounds", "point (%.1f,%.1f) is outside the captured view %sx%s" % (x, y, view_w, view_h))
    sx = (fx / float(view_w)) * float(stream_w)
    sy = (fy / float(view_h)) * float(stream_h)
    if sx < 0.0 or sy < 0.0 or sx >= float(stream_w) or sy >= float(stream_h):
        raise BridgeError("out_of_bounds", "mapped point is outside the portal stream")
    return sx, sy


def aspect_matches(w1, h1, w2, h2, tolerance=0.03):
    if w1 <= 0 or h1 <= 0 or w2 <= 0 or h2 <= 0:
        return False
    a = float(w1) / float(h1)
    b = float(w2) / float(h2)
    return abs(a / b - 1.0) <= tolerance


def png_dimensions(data):
    if not isinstance(data, (bytes, bytearray)) or len(data) < 24:
        return None
    if data[0:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    w, h = struct.unpack(">II", data[16:24])
    if w <= 0 or h <= 0:
        return None
    return int(w), int(h)


def _uri_to_path(uri):
    parsed = urllib.parse.urlparse(uri)
    if parsed.scheme and parsed.scheme != "file":
        raise BridgeError("protocol_error", "unexpected screenshot URI scheme: %s" % parsed.scheme)
    return urllib.parse.unquote(parsed.path)


def load_gi():
    try:
        import gi
        gi.require_version("Gio", "2.0")
        gi.require_version("GLib", "2.0")
        from gi.repository import Gio, GLib
        return Gio, GLib, None
    except Exception as exc:  # noqa: BLE001 - report missing GI clearly
        return None, None, str(exc)


def _unwrap(GLib, value):
    if GLib is not None and isinstance(value, GLib.Variant):
        try:
            value = value.unpack()
        except Exception:  # noqa: BLE001
            return None
    if isinstance(value, dict):
        return {str(k): _unwrap(GLib, v) for k, v in value.items()}
    if isinstance(value, tuple):
        return tuple(_unwrap(GLib, v) for v in value)
    if isinstance(value, list):
        return [_unwrap(GLib, v) for v in value]
    return value


def _variant_u(GLib, value):
    return GLib.Variant("u", int(value))


def _variant_b(GLib, value):
    return GLib.Variant("b", bool(value))


def _variant_s(GLib, value):
    return GLib.Variant("s", str(value))


def _valid_token(token):
    return bool(token) and token[0].isalpha() and all(c.isalnum() or c == "_" for c in token)


def _new_token(prefix):
    return "%s_%08x" % (prefix, random.getrandbits(32))


def _gst_probe():
    info = {
        "available": False,
        "gst": False,
        "elements": {},
        "png_encoder": None,
        "missing": [],
        "error": None,
    }
    try:
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
        Gst.init_check(None)
        info["gst"] = True
    except Exception as exc:  # noqa: BLE001
        info["error"] = str(exc)
        info["missing"] = ["Gst 1.0"]
        return info
    try:
        needed = ["pipewiresrc", "videoconvert", "appsink"]
        missing = []
        for name in needed:
            present = bool(Gst.ElementFactory.find(name))
            info["elements"][name] = present
            if not present:
                missing.append(name)
        if Gst.ElementFactory.find("pngenc"):
            info["elements"]["pngenc"] = True
            info["png_encoder"] = "pngenc"
        else:
            info["elements"]["pngenc"] = False
            if Gst.ElementFactory.find("jpegenc"):
                info["elements"]["jpegenc"] = True
            else:
                info["elements"]["jpegenc"] = False
            try:
                gi.require_version("GdkPixbuf", "2.0")
                from gi.repository import GdkPixbuf  # noqa: F401
                info["png_encoder"] = "gdkpixbuf"
            except Exception:  # noqa: BLE001
                info["png_encoder"] = None
                if "pngenc" not in missing:
                    missing.append("pngenc/gdkpixbuf")
        info["missing"] = missing
        info["available"] = not missing
    except Exception as exc:  # noqa: BLE001
        info["error"] = str(exc)
        info["available"] = False
    return info


def probe_capabilities():
    """Read-only capability probe (never activates the portal)."""
    out = {
        "version": VERSION,
        "protocol": PROTOCOL,
        "python": sys.version.split()[0],
        "pygobject": False,
        "pygobject_version": None,
        "gio": False,
        "dbus": False,
        "portal": False,
        "portal_owner": False,
        "portal_activatable": False,
        "screenCast": False,
        "remoteDesktop": False,
        "globalShortcuts": False,
        "screenCastVersion": 0,
        "remoteDesktopVersion": 0,
        "availableSourceTypes": 0,
        "availableCursorModes": 0,
        "availableDeviceTypes": 0,
        "gst": _gst_probe(),
        "pipewireCaptureAvailable": False,
        "pipewireCaptureReason": None,
        "pipewireSocket": False,
        "errors": {},
    }
    Gio, GLib, err = load_gi()
    out["pygobject"] = Gio is not None
    if Gio is None:
        out["errors"]["gi"] = err or "PyGObject unavailable"
    else:
        try:
            import gi
            out["pygobject_version"] = getattr(gi, "__version__", None)
        except Exception:  # noqa: BLE001
            pass
        out["gio"] = True
        try:
            bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
            out["dbus"] = True
        except Exception as exc:  # noqa: BLE001
            out["errors"]["dbus"] = str(exc)
            bus = None
        if bus is not None:
            try:
                owner = bus.call_sync(
                    "org.freedesktop.DBus", "/org/freedesktop/DBus",
                    "org.freedesktop.DBus", "NameHasOwner",
                    GLib.Variant("(s)", (PORTAL_BUS,)),
                    GLib.VariantType.new("(b)"), Gio.DBusCallFlags.NONE, 2000, None,
                ).unpack()[0]
                out["portal_owner"] = bool(owner)
            except Exception as exc:  # noqa: BLE001
                out["errors"]["NameHasOwner"] = str(exc)
            try:
                names = bus.call_sync(
                    "org.freedesktop.DBus", "/org/freedesktop/DBus",
                    "org.freedesktop.DBus", "ListActivatableNames",
                    None, GLib.VariantType.new("(as)"), Gio.DBusCallFlags.NONE, 2000, None,
                ).unpack()[0]
                out["portal_activatable"] = PORTAL_BUS in list(names)
            except Exception as exc:  # noqa: BLE001
                out["errors"]["ListActivatableNames"] = str(exc)
            out["portal"] = out["portal_owner"] or out["portal_activatable"]
            # Only introspect Properties when the portal is already owned;
            # probing must not activate the service.
            if out["portal_owner"]:
                props = _portal_props(Gio, GLib, bus)
                out["errors"].update(props.pop("errors", {}))
                sc = props.get("ScreenCast")
                rd = props.get("RemoteDesktop")
                if isinstance(sc, dict):
                    out["screenCast"] = True
                    out["screenCastVersion"] = int(sc.get("version", 0) or 0)
                    out["availableSourceTypes"] = int(sc.get("AvailableSourceTypes", 0) or 0)
                    out["availableCursorModes"] = int(sc.get("AvailableCursorModes", 0) or 0)
                if isinstance(rd, dict):
                    out["remoteDesktop"] = True
                    out["remoteDesktopVersion"] = int(rd.get("version", 0) or 0)
                    out["availableDeviceTypes"] = int(rd.get("AvailableDeviceTypes", 0) or 0)
                out["globalShortcuts"] = "GlobalShortcuts" in props
    runtime = os.environ.get("XDG_RUNTIME_DIR", "")
    out["pipewireSocket"] = bool(runtime) and os.path.exists(os.path.join(runtime, "pipewire-0"))
    if not out["gst"]["available"]:
        out["pipewireCaptureAvailable"] = False
        out["pipewireCaptureReason"] = "gstreamer_unavailable: missing %s" % (", ".join(out["gst"].get("missing") or []) or (out["gst"].get("error") or "GStreamer"))
    elif not out["dbus"]:
        out["pipewireCaptureAvailable"] = False
        out["pipewireCaptureReason"] = "dbus_unavailable"
    elif not out["screenCast"]:
        out["pipewireCaptureAvailable"] = False
        out["pipewireCaptureReason"] = "screencast_unavailable"
    else:
        out["pipewireCaptureAvailable"] = True
        out["pipewireCaptureReason"] = None
    return out


def _properties_get_all(Gio, GLib, bus, iface):
    try:
        reply = bus.call_sync(
            PORTAL_BUS, PORTAL_PATH, "org.freedesktop.DBus.Properties", "GetAll",
            GLib.Variant("(s)", (iface,)), GLib.VariantType.new("(a{sv})"),
            Gio.DBusCallFlags.NONE, 3000, None,
        )
        return _unwrap(GLib, reply.unpack()[0])
    except Exception as exc:  # noqa: BLE001
        return {"__error__": str(exc)}


def _portal_props(Gio, GLib, bus):
    out = {"errors": {}}
    for iface, key in (
        (IFACE_SCREENCAST, "ScreenCast"),
        (IFACE_REMOTEDESKTOP, "RemoteDesktop"),
        ("org.freedesktop.portal.GlobalShortcuts", "GlobalShortcuts"),
    ):
        props = _properties_get_all(Gio, GLib, bus, iface)
        if "__error__" in props:
            err = props["__error__"]
            # Missing interface means absent; remember other failures.
            if ("UnknownInterface" not in err and "UnknownMethod" not in err
                    and "No such interface" not in err):
                out["errors"][key] = err
        else:
            out[key] = props
    return out


class PortalBridge:
    def __init__(self, event_callback=None):
        self.Gio, self.GLib, self._gi_error = load_gi()
        self.bus = None
        self.event_callback = event_callback
        self.session_handle = None
        self.session_interface = None
        self.session_sub = None
        self.devices = 0
        self.streams = []
        self.stream = None
        self.restore_token = ""
        self.revoked = False
        self.revoke_reason = None
        self.held_buttons = set()
        self.held_keycodes = set()
        self.held_keysyms = set()
        self.pw_fd = None
        self.pw_fd_list = None
        self.pw_error = None
        self.pw_capture_available = False
        self.pipeline = None
        self.appsink = None
        self.pipeline_uses_gdkpixbuf = False
        self.pipeline_target = None
        self.force_path_target = False
        self.gst_info = None
        self.frame_width = 0
        self.frame_height = 0
        self._stop = False
        self._fatal_stop = False
        self.last_use = time.monotonic()

    # ── lifecycle / bus ──────────────────────────────────────────────────
    def _require_gi(self):
        if self.Gio is None:
            raise BridgeError("dependency_missing", "PyGObject (python3-gi) unavailable: %s" % (self._gi_error or "not installed"))

    def _ensure_bus(self):
        self._require_gi()
        if self.bus is not None:
            return self.bus
        try:
            self.bus = self.Gio.bus_get_sync(self.Gio.BusType.SESSION, None)
        except Exception as exc:  # noqa: BLE001
            raise BridgeError("dbus_unavailable", "cannot connect to the D-Bus session bus: %s" % exc)
        return self.bus

    def pump(self, timeout_ms=0):
        if self.GLib is None:
            if timeout_ms > 0:
                time.sleep(timeout_ms / 1000.0)
            return
        ctx = self.GLib.MainContext.default()
        if timeout_ms <= 0:
            while ctx.pending():
                ctx.iteration(False)
            return
        deadline = time.monotonic() + timeout_ms / 1000.0
        while True:
            while ctx.pending():
                ctx.iteration(False)
            if time.monotonic() >= deadline:
                break
            time.sleep(min(0.01, max(0.001, deadline - time.monotonic())))

    def _emit_event(self, event, **fields):
        if self.event_callback is not None:
            payload = {"type": "event", "event": event}
            payload.update(fields)
            try:
                self.event_callback(payload)
            except Exception:  # noqa: BLE001
                pass

    def _dbus_error(self, exc, context):
        name = ""
        try:
            name = exc.get_remote_error() or ""
        except Exception:  # noqa: BLE001
            pass
        msg = str(exc)
        low = (name + " " + msg).lower()
        if "notsupported" in low or "unknownmethod" in low or "notimplemented" in low or "enotup" in low:
            return BridgeError("unsupported", "%s: %s" % (context, msg))
        if "accessdenied" in low or "permission" in low or "not authorized" in low:
            return BridgeError("permission_denied", "%s: %s" % (context, msg))
        if "cancelled" in low or "canceled" in low:
            return BridgeError("cancelled", "%s: %s" % (context, msg))
        if "unknownobject" in low or "nosuchobject" in low:
            return BridgeError("revoked", "%s: %s" % (context, msg))
        return BridgeError("portal_error", "%s: %s" % (context, msg))

    def _predicted_request_path(self, token):
        sender = self.bus.get_unique_name().lstrip(":").replace(".", "_")
        return "%s/request/%s/%s" % (PORTAL_PATH, sender, token)

    def _subscribe_response(self, path, state):
        def on_response(conn, sender_name, object_path, interface_name, signal_name, params):
            if object_path != path:
                return
            try:
                code, results = params.unpack()
                state["code"] = int(code)
                state["results"] = _unwrap(self.GLib, results)
            except Exception as exc:  # noqa: BLE001
                state["parse_error"] = str(exc)
            state["done"] = True

        return self.bus.signal_subscribe(
            PORTAL_BUS, IFACE_REQUEST, "Response", path, None,
            self.Gio.DBusSignalFlags.NONE, on_response,
        )

    def _close_request_path(self, path):
        if not path or self.bus is None:
            return
        try:
            self.bus.call_sync(
                PORTAL_BUS, path, IFACE_REQUEST, "Close", None, None,
                self.Gio.DBusCallFlags.NONE, 1000, None,
            )
        except Exception:  # noqa: BLE001
            pass

    def _call_request(self, iface, method, make_params, timeout_ms, context):
        self._ensure_bus()
        token = _new_token("bd_req")
        predicted = self._predicted_request_path(token)
        state = {"done": False, "code": None, "results": {}}
        sub = self._subscribe_response(predicted, state)
        actual = predicted
        try:
            params = make_params(token)
            try:
                reply = self.bus.call_sync(
                    PORTAL_BUS, PORTAL_PATH, iface, method, params,
                    self.GLib.VariantType.new("(o)"), self.Gio.DBusCallFlags.NONE,
                    10000, None,
                )
                actual = reply.unpack()[0]
            except Exception as exc:  # noqa: BLE001
                raise self._dbus_error(exc, "%s.%s" % (iface.split(".")[-1], method))
            if actual and actual != predicted:
                self.bus.signal_unsubscribe(sub)
                sub = self._subscribe_response(actual, state)
            deadline = time.monotonic() + timeout_ms / 1000.0
            while not state["done"]:
                if self._stop:
                    self._close_request_path(actual)
                    raise BridgeError("cancelled", "%s cancelled" % context)
                if time.monotonic() >= deadline:
                    self._close_request_path(actual)
                    raise BridgeError("timeout", "%s timed out after %d ms" % (context, timeout_ms))
                self.pump(20)
            if "parse_error" in state:
                raise BridgeError("protocol_error", "%s response parse error: %s" % (context, state["parse_error"]))
            code = int(state.get("code"))
            if code == 1:
                raise BridgeError("user_denied", "%s was cancelled by the user" % context)
            if code == 2:
                raise BridgeError("cancelled", "%s ended without a result" % context)
            if code != 0:
                raise BridgeError("portal_error", "%s failed with response code %d" % (context, code))
            results = state.get("results") or {}
            if isinstance(results, (list, tuple)) and len(results) == 1 and isinstance(results[0], dict):
                results = results[0]
            if not isinstance(results, dict):
                raise BridgeError("protocol_error", "%s returned malformed results" % context)
            return results
        finally:
            try:
                self.bus.signal_unsubscribe(sub)
            except Exception:  # noqa: BLE001
                pass

    def _subscribe_closed(self, session_handle):
        def on_closed(conn, sender_name, object_path, interface_name, signal_name, params):
            if object_path != session_handle:
                return
            reason = "portal_session_closed"
            try:
                details = _unwrap(self.GLib, params)
                if isinstance(details, tuple) and details and isinstance(details[0], dict):
                    details = details[0]
                if isinstance(details, dict) and details.get("reason"):
                    reason = str(details.get("reason"))
            except Exception:  # noqa: BLE001
                pass
            self._handle_session_closed(reason)

        return self.bus.signal_subscribe(
            PORTAL_BUS, IFACE_SESSION, "Closed", session_handle, None,
            self.Gio.DBusSignalFlags.NONE, on_closed,
        )

    def _handle_session_closed(self, reason):
        if self.session_handle is None and not self.revoked:
            self.revoked = True
            self.revoke_reason = reason
        elif self.session_handle is not None:
            self.revoked = True
            self.revoke_reason = reason
        self.held_buttons.clear()
        self.held_keycodes.clear()
        self.held_keysyms.clear()
        self._close_capture_pipeline()
        self._close_pipewire_fd()
        self.pw_capture_available = False
        self.session_handle = None
        self.session_interface = None
        self.stream = None
        self.streams = []
        self.devices = 0
        self._emit_event("revoked", reason=reason)

    # ── portal capabilities / session handshake ──────────────────────────
    def _probe_props(self):
        self._ensure_bus()
        props = _portal_props(self.Gio, self.GLib, self.bus)
        errors = props.pop("errors", {})
        return props, errors

    def _close_session_quiet(self):
        if self.bus is not None and self.session_handle:
            try:
                self.bus.call_sync(
                    PORTAL_BUS, self.session_handle, IFACE_SESSION, "Close", None, None,
                    self.Gio.DBusCallFlags.NONE, 1000, None,
                )
            except Exception:  # noqa: BLE001
                pass
        if self.session_sub is not None and self.bus is not None:
            try:
                self.bus.signal_unsubscribe(self.session_sub)
            except Exception:  # noqa: BLE001
                pass
        self.session_sub = None
        self.session_handle = None
        self.session_interface = None
        self.devices = 0
        self.streams = []
        self.stream = None
        self.restore_token = ""

    def _release_held(self, notify=True):
        buttons = list(self.held_buttons)
        codes = list(self.held_keycodes)
        keysyms = list(self.held_keysyms)
        self.held_buttons.clear()
        self.held_keycodes.clear()
        self.held_keysyms.clear()
        if not notify or self.session_handle is None:
            return
        for code in buttons:
            try:
                self._notify("NotifyPointerButton", "(oa{sv}iu)", self.session_handle, {}, int(code), 0, timeout_ms=1000)
            except Exception:  # noqa: BLE001
                pass
        for code in codes:
            try:
                self._notify("NotifyKeyboardKeycode", "(oa{sv}iu)", self.session_handle, {}, int(code), 0, timeout_ms=1000)
            except Exception:  # noqa: BLE001
                pass
        for sym in keysyms:
            try:
                self._notify("NotifyKeyboardKeysym", "(oa{sv}iu)", self.session_handle, {}, int(sym), 0, timeout_ms=1000)
            except Exception:  # noqa: BLE001
                pass

    def close(self):
        self._release_held(notify=True)
        self._close_capture_pipeline()
        self._close_pipewire_fd()
        self._close_session_quiet()
        self.revoked = False
        self.revoke_reason = None
        self.pw_capture_available = False
        self.pw_error = None
        self.force_path_target = False
        self.last_use = time.monotonic()
        return True

    def authorize(self, params):
        if self.session_handle is not None and not self.revoked:
            return self.session_summary()
        if self.revoked:
            self._close_session_quiet()
            self.revoked = False
            self.revoke_reason = None
        self._require_gi()
        self._ensure_bus()
        props, prop_errors = self._probe_props()
        sc = props.get("ScreenCast") if isinstance(props.get("ScreenCast"), dict) else None
        rd = props.get("RemoteDesktop") if isinstance(props.get("RemoteDesktop"), dict) else None
        if sc is None:
            detail = prop_errors.get("ScreenCast") or "org.freedesktop.portal.ScreenCast is not available"
            raise BridgeError("unsupported", "portal ScreenCast interface unavailable: %s" % detail)
        sc_version = int(sc.get("version", 0) or 0)
        rd_version = int(rd.get("version", 0) or 0) if rd else 0
        avail_sources = int(sc.get("AvailableSourceTypes", 0) or 0)
        avail_cursors = int(sc.get("AvailableCursorModes", 0) or 0)
        avail_devices = int(rd.get("AvailableDeviceTypes", 0) or 0) if rd else 0
        requested_devices = _clamp_int(params.get("devices", DEVICE_KEYBOARD | DEVICE_POINTER), 0, 7)
        requested_sources = _clamp_int(params.get("sourceTypes", SOURCE_MONITOR), 1, 7)
        parent_window = str(params.get("parentWindow", "") or "")
        persist_mode = _clamp_int(params.get("persistMode", 0), 0, 2)
        restore_token = str(params.get("restoreToken", "") or "")
        cursor_param = params.get("cursorMode")
        timeout_start_ms = _clamp_int(os.environ.get("BLOOD_DRIVE_PORTAL_START_TIMEOUT_MS", 180000), 1000, 600000)
        timeout_select_ms = _clamp_int(os.environ.get("BLOOD_DRIVE_PORTAL_SELECT_TIMEOUT_MS", 15000), 1000, 120000)

        device_mask = requested_devices & avail_devices
        if requested_devices and device_mask == 0:
            raise BridgeError("unsupported", "portal RemoteDesktop device types unavailable (requested %d, available %d)" % (requested_devices, avail_devices))
        source_mask = requested_sources & avail_sources
        if source_mask == 0 or (source_mask & SOURCE_MONITOR) == 0:
            raise BridgeError("unsupported", "portal ScreenCast cannot provide a monitor stream (requested %d, available %d)" % (requested_sources, avail_sources))
        source_mask = SOURCE_MONITOR
        session_iface = IFACE_REMOTEDESKTOP if device_mask else IFACE_SCREENCAST

        cursor_mode = None
        if sc_version >= 2 and avail_cursors:
            if cursor_param is not None and (int(cursor_param) & avail_cursors):
                cursor_mode = int(cursor_param)
            elif avail_cursors & 1:
                cursor_mode = 1
            elif avail_cursors & 2:
                cursor_mode = 2
        elif cursor_param is not None:
            cursor_mode = None  # not supported by this ScreenCast version

        session_token = _new_token("bd_sess")

        def create_params(token):
            opts = {
                "handle_token": _variant_s(self.GLib, token),
                "session_handle_token": _variant_s(self.GLib, session_token),
            }
            return self.GLib.Variant("(a{sv})", (opts,))

        create_results = self._call_request(session_iface, "CreateSession", create_params, timeout_select_ms, "CreateSession")
        session_handle = create_results.get("session_handle")
        if not isinstance(session_handle, str) or not session_handle.startswith("/"):
            session_handle = "%s/session/%s/%s" % (
                PORTAL_PATH, self.bus.get_unique_name().lstrip(":").replace(".", "_"), session_token,
            )
        self.session_handle = session_handle
        self.session_interface = session_iface
        self.session_sub = self._subscribe_closed(session_handle)
        ok = False
        try:
            if device_mask:
                def devices_params(token):
                    opts = {
                        "handle_token": _variant_s(self.GLib, token),
                        "types": _variant_u(self.GLib, device_mask),
                    }
                    if rd_version >= 2 and persist_mode > 0:
                        opts["persist_mode"] = _variant_u(self.GLib, persist_mode)
                    if rd_version >= 2 and restore_token:
                        opts["restore_token"] = _variant_s(self.GLib, restore_token)
                    return self.GLib.Variant("(oa{sv})", (session_handle, opts))
                self._call_request(IFACE_REMOTEDESKTOP, "SelectDevices", devices_params, timeout_select_ms, "SelectDevices")

            def sources_params(token):
                opts = {
                    "handle_token": _variant_s(self.GLib, token),
                    "types": _variant_u(self.GLib, source_mask),
                    "multiple": _variant_b(self.GLib, False),
                }
                if cursor_mode is not None:
                    opts["cursor_mode"] = _variant_u(self.GLib, cursor_mode)
                if sc_version >= 4 and persist_mode > 0:
                    opts["persist_mode"] = _variant_u(self.GLib, persist_mode)
                if sc_version >= 4 and restore_token:
                    opts["restore_token"] = _variant_s(self.GLib, restore_token)
                return self.GLib.Variant("(oa{sv})", (session_handle, opts))
            self._call_request(IFACE_SCREENCAST, "SelectSources", sources_params, timeout_select_ms, "SelectSources")

            def start_params(token):
                opts = {"handle_token": _variant_s(self.GLib, token)}
                return self.GLib.Variant("(osa{sv})", (session_handle, parent_window, opts))
            start_results = self._call_request(session_iface, "Start", start_params, timeout_start_ms, "Start")

            granted = int(start_results.get("devices", device_mask if device_mask else 0) or 0) & device_mask if device_mask else 0
            streams_raw = start_results.get("streams", [])
            if not isinstance(streams_raw, (list, tuple)) or len(streams_raw) != 1:
                raise BridgeError("unsupported", "portal ScreenCast must return exactly one stream (got %d)" % (len(streams_raw) if isinstance(streams_raw, (list, tuple)) else 0))
            entry = streams_raw[0]
            if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                raise BridgeError("protocol_error", "malformed portal stream entry")
            node_id = int(entry[0])
            sprops = entry[1] if isinstance(entry[1], dict) else {}
            size = sprops.get("size")
            if not isinstance(size, (list, tuple)) or len(size) != 2:
                raise BridgeError("protocol_error", "portal stream has no size; refusing to map input")
            sw, sh = int(size[0]), int(size[1])
            if sw <= 0 or sh <= 0:
                raise BridgeError("protocol_error", "portal stream has invalid size %sx%s" % (sw, sh))
            source_type = sprops.get("source_type")
            if source_type is not None and int(source_type) != SOURCE_MONITOR:
                raise BridgeError("unsupported", "portal stream is not a monitor stream (source_type=%s)" % source_type)
            stream = {
                "nodeId": node_id,
                "width": sw,
                "height": sh,
                "sourceType": int(source_type) if source_type is not None else SOURCE_MONITOR,
                "hasPosition": False,
            }
            pos = sprops.get("position")
            if isinstance(pos, (list, tuple)) and len(pos) == 2:
                stream["hasPosition"] = True
                stream["x"] = int(pos[0])
                stream["y"] = int(pos[1])
            if sprops.get("id") is not None:
                stream["id"] = str(sprops.get("id"))
            if sprops.get("mapping_id") is not None:
                stream["mappingId"] = str(sprops.get("mapping_id"))
            serial = sprops.get("pipewire-serial")
            if serial is not None:
                try:
                    stream["pipewireSerial"] = int(serial)
                except (TypeError, ValueError):
                    pass
            self.streams = [stream]
            self.stream = stream
            self.devices = granted
            self.restore_token = str(start_results.get("restore_token", "") or "")
            self.revoked = False
            self.revoke_reason = None
            # Open PipeWire remote only when a frame encoder is available;
            # input-only mode must not depend on GStreamer/PipeWire.
            self.gst_info = _gst_probe()
            self.pw_error = None
            self.pw_capture_available = False
            if not self.gst_info.get("available"):
                self.pw_error = "gstreamer_unavailable: missing %s" % (", ".join(self.gst_info.get("missing") or []) or (self.gst_info.get("error") or "GStreamer"))
            else:
                try:
                    self._open_pipewire_remote()
                    self.pw_capture_available = True
                except Exception as exc:  # noqa: BLE001
                    self.pw_error = str(exc)
                    self.pw_capture_available = False
            ok = True
        finally:
            if not ok:
                self._close_session_quiet()
                if self.session_sub is not None and self.bus is not None:
                    try:
                        self.bus.signal_unsubscribe(self.session_sub)
                    except Exception:  # noqa: BLE001
                        pass
                self.session_sub = None
        return self.session_summary()

    def _open_pipewire_remote(self):
        self._close_pipewire_fd()
        fd_list = self.Gio.UnixFDList.new()
        try:
            reply, out_fd_list = self.bus.call_with_unix_fd_list_sync(
                PORTAL_BUS, PORTAL_PATH, IFACE_SCREENCAST, "OpenPipeWireRemote",
                self.GLib.Variant("(oa{sv})", (self.session_handle, {})),
                self.GLib.VariantType.new("(h)"), self.Gio.DBusCallFlags.NONE,
                5000, fd_list, None,
            )
        except Exception as exc:  # noqa: BLE001
            raise self._dbus_error(exc, "OpenPipeWireRemote")
        index = int(reply.unpack()[0])
        fd = out_fd_list.get(index)
        if fd < 0:
            raise BridgeError("capture_unavailable", "OpenPipeWireRemote returned an invalid fd")
        # Gio duplicates the fd for the caller; keep both out_fd_list and fd
        # alive for the session lifetime.
        self.pw_fd = fd
        self.pw_fd_list = out_fd_list

    def _close_pipewire_fd(self):
        if self.pw_fd is not None:
            try:
                os.close(self.pw_fd)
            except OSError:
                pass
        self.pw_fd = None
        self.pw_fd_list = None

    def _close_capture_pipeline(self):
        pipe = self.pipeline
        self.pipeline = None
        self.appsink = None
        self.pipeline_uses_gdkpixbuf = False
        self.pipeline_target = None
        if pipe is not None:
            try:
                import gi
                gi.require_version("Gst", "1.0")
                from gi.repository import Gst
                Gst.init_check(None)
                pipe.set_state(Gst.State.NULL)
            except Exception:  # noqa: BLE001
                pass

    def session_summary(self):
        summary = {
            "authorized": self.session_handle is not None and not self.revoked,
            "revoked": self.revoked,
            "revokeReason": self.revoke_reason,
            "sessionHandle": self.session_handle,
            "devices": self.devices,
            "streams": list(self.streams),
            "restoreToken": self.restore_token,
            "pipewireCaptureAvailable": bool(self.pw_capture_available and self.pw_fd is not None),
            "pipewireError": self.pw_error,
        }
        return summary

    # ── portal input ─────────────────────────────────────────────────────
    def _require_session(self):
        if self.revoked:
            raise BridgeError("revoked", "portal session was revoked: %s" % (self.revoke_reason or "closed"))
        if self.session_handle is None or self.stream is None:
            raise BridgeError("not_authorized", "portal session is not authorized; run authorize first")

    def _require_device(self, bit, label):
        self._require_session()
        if not (self.devices & bit):
            raise BridgeError("permission_denied", "portal did not grant %s input (granted mask %d)" % (label, self.devices))

    def _notify(self, method, signature, *args, timeout_ms=3000):
        self._require_session()
        idx = 0
        # Notify methods live on RemoteDesktop regardless of session interface.
        iface = IFACE_REMOTEDESKTOP
        variant = self.GLib.Variant(signature, args)
        try:
            self.bus.call_sync(
                PORTAL_BUS, PORTAL_PATH, iface, method, variant, None,
                self.Gio.DBusCallFlags.NONE, int(timeout_ms), None,
            )
        except Exception as exc:  # noqa: BLE001
            raise self._dbus_error(exc, method)

    def pointer_motion_absolute_stream(self, sx, sy, node_id=None):
        self._require_device(DEVICE_POINTER, "pointer")
        stream = self.stream
        if stream is None:
            raise BridgeError("not_authorized", "no portal stream")
        if node_id is not None and int(node_id) != int(stream["nodeId"]):
            raise BridgeError("protocol_error", "stream node %s does not match session stream %s" % (node_id, stream["nodeId"]))
        sw = float(stream["width"])
        sh = float(stream["height"])
        if sx < 0.0 or sy < 0.0 or sx >= sw or sy >= sh:
            raise BridgeError("out_of_bounds", "pointer target outside stream logical space")
        self._notify(
            "NotifyPointerMotionAbsolute", "(oa{sv}udd)",
            self.session_handle, {}, int(stream["nodeId"]), float(sx), float(sy),
        )

    def pointer_motion_view(self, x, y, view):
        self._require_device(DEVICE_POINTER, "pointer")
        v = view or {}
        vx = float(v.get("x", 0.0))
        vy = float(v.get("y", 0.0))
        vw = float(v.get("width", self.stream["width"]))
        vh = float(v.get("height", self.stream["height"]))
        sw = float(self.stream["width"])
        sh = float(self.stream["height"])
        if not aspect_matches(vw, vh, sw, sh, 0.05):
            raise BridgeError("geometry_mismatch", "view aspect %.3f does not match portal stream aspect %.3f" % (vw / max(vh, 1.0), sw / max(sh, 1.0)))
        sx, sy = map_frame_to_stream(x, y, vx, vy, vw, vh, sw, sh)
        self.pointer_motion_absolute_stream(sx, sy)

    def _button(self, code, down):
        self._require_device(DEVICE_POINTER, "pointer")
        if down:
            self._notify("NotifyPointerButton", "(oa{sv}iu)", self.session_handle, {}, int(code), 1)
            self.held_buttons.add(int(code))
        else:
            try:
                self._notify("NotifyPointerButton", "(oa{sv}iu)", self.session_handle, {}, int(code), 0)
            finally:
                self.held_buttons.discard(int(code))

    def _tap_button(self, code, hold_ms=30):
        self._button(code, True)
        try:
            time.sleep(hold_ms / 1000.0)
        finally:
            self._button(code, False)

    def _keycode(self, code, down):
        self._require_device(DEVICE_KEYBOARD, "keyboard")
        if down:
            self._notify("NotifyKeyboardKeycode", "(oa{sv}iu)", self.session_handle, {}, int(code), 1)
            self.held_keycodes.add(int(code))
        else:
            try:
                self._notify("NotifyKeyboardKeycode", "(oa{sv}iu)", self.session_handle, {}, int(code), 0)
            finally:
                self.held_keycodes.discard(int(code))

    def _keysym(self, sym, down):
        self._require_device(DEVICE_KEYBOARD, "keyboard")
        if down:
            self._notify("NotifyKeyboardKeysym", "(oa{sv}iu)", self.session_handle, {}, int(sym), 1)
            self.held_keysyms.add(int(sym))
        else:
            try:
                self._notify("NotifyKeyboardKeysym", "(oa{sv}iu)", self.session_handle, {}, int(sym), 0)
            finally:
                self.held_keysyms.discard(int(sym))

    def _tap_plan(self, plan, hold_ms=10):
        kind = plan[0]
        if kind == "keycode":
            code = plan[1]
            shift = plan[2] if len(plan) > 2 else False
            if shift:
                self._keycode(42, True)
                try:
                    self._keycode(code, True)
                    try:
                        time.sleep(hold_ms / 1000.0)
                    finally:
                        self._keycode(code, False)
                finally:
                    self._keycode(42, False)
            else:
                self._keycode(code, True)
                try:
                    time.sleep(hold_ms / 1000.0)
                finally:
                    self._keycode(code, False)
        else:
            sym = plan[1]
            self._keysym(sym, True)
            try:
                time.sleep(hold_ms / 1000.0)
            finally:
                self._keysym(sym, False)

    def pointer_axis_discrete(self, axis, steps):
        self._require_device(DEVICE_POINTER, "pointer")
        self._notify("NotifyPointerAxisDiscrete", "(oa{sv}ui)", self.session_handle, {}, int(axis), int(steps))

    def pointer_axis_continuous(self, dx, dy):
        self._require_device(DEVICE_POINTER, "pointer")
        self._notify("NotifyPointerAxis", "(oa{sv}dd)", self.session_handle, {}, float(dx), float(dy))

    def scroll(self, dx, dy):
        sdx = scroll_steps(dx)
        sdy = scroll_steps(dy)
        if sdx == 0 and sdy == 0:
            return
        cdx = 0.0
        cdy = 0.0
        if sdy != 0:
            try:
                self.pointer_axis_discrete(0, sdy)
            except BridgeError as exc:
                if exc.code != "unsupported":
                    raise
                cdy = axis_pixels(dy)
        if sdx != 0:
            try:
                self.pointer_axis_discrete(1, sdx)
            except BridgeError as exc:
                if exc.code != "unsupported":
                    raise
                cdx = axis_pixels(dx)
        if cdx != 0.0 or cdy != 0.0:
            self.pointer_axis_continuous(cdx, cdy)

    def type_text(self, text):
        self._require_device(DEVICE_KEYBOARD, "keyboard")
        try:
            plans = text_plan(text)
        except ValueError as exc:
            raise BridgeError("invalid_input", str(exc))
        for plan in plans:
            self._tap_plan(plan, hold_ms=8)
            time.sleep(0.004)

    def key_combo(self, combo):
        self._require_device(DEVICE_KEYBOARD, "keyboard")
        try:
            mods, plan = combo_plan(combo)
        except ValueError as exc:
            raise BridgeError("invalid_input", str(exc))
        pressed = []
        try:
            for mod in mods:
                code = MODIFIER_KEYCODES[mod]
                self._keycode(code, True)
                pressed.append(code)
            self._tap_plan(plan, hold_ms=10)
        finally:
            for code in reversed(pressed):
                try:
                    self._keycode(code, False)
                except Exception:  # noqa: BLE001
                    self.held_keycodes.discard(code)

    def handle_action(self, action, view=None):
        if not isinstance(action, dict):
            raise BridgeError("invalid_input", "action must be an object")
        name = str(action.get("name", "")).strip().lower()
        self.last_use = time.monotonic()
        if name in ("wait",):
            ms = _clamp_int(action.get("ms", 0), 0, 3000)
            time.sleep(ms / 1000.0)
            return
        self._require_session()
        if name == "move":
            self.pointer_motion_view(float(action.get("x", 0.0)), float(action.get("y", 0.0)), view)
        elif name == "click":
            self.pointer_motion_view(float(action.get("x", 0.0)), float(action.get("y", 0.0)), view)
            try:
                code = button_code(action.get("button", "left"))
            except ValueError as exc:
                raise BridgeError("invalid_input", str(exc))
            count = _clamp_int(action.get("count", 1), 1, 3)
            for i in range(count):
                self._tap_button(code)
                if i + 1 < count:
                    time.sleep(0.04)
        elif name == "drag":
            x = float(action.get("x", 0.0))
            y = float(action.get("y", 0.0))
            x2 = float(action.get("x2", x))
            y2 = float(action.get("y2", y))
            try:
                code = button_code(action.get("button", "left"))
            except ValueError as exc:
                raise BridgeError("invalid_input", str(exc))
            duration_ms = _clamp_int(action.get("duration_ms", 350), 0, 5000)
            self.pointer_motion_view(x, y, view)
            self._button(code, True)
            try:
                steps = max(1, min(20, int(max(20, duration_ms) / 25)))
                for i in range(1, steps + 1):
                    time.sleep(max(0.001, duration_ms / 1000.0 / steps))
                    t = i / float(steps)
                    self.pointer_motion_view(x + (x2 - x) * t, y + (y2 - y) * t, view)
                time.sleep(0.03)
            finally:
                try:
                    self._button(code, False)
                except Exception:  # noqa: BLE001
                    self.held_buttons.discard(int(code))
        elif name == "scroll":
            if action.get("x") is not None and action.get("y") is not None:
                self.pointer_motion_view(float(action.get("x")), float(action.get("y")), view)
            self.scroll(float(action.get("dx", 0.0) or 0.0), float(action.get("dy", 0.0) or 0.0))
        elif name in ("type", "type_text", "typetext"):
            self.type_text(str(action.get("text", "") or ""))
        elif name == "key":
            self.key_combo(str(action.get("key", action.get("combo", "")) or ""))
        else:
            raise BridgeError("invalid_input", "unsupported portal input action: %s" % name)

    # ── PipeWire frame capture ───────────────────────────────────────────
    def _ensure_pipeline(self):
        if self.pipeline is not None and self.appsink is not None:
            return
        if not self.pw_capture_available or self.pw_fd is None:
            raise BridgeError("capture_unavailable", self.pw_error or "PipeWire capture is unavailable")
        self._require_session()
        if not self.gst_info:
            self.gst_info = _gst_probe()
        if not self.gst_info.get("available"):
            raise BridgeError("capture_unavailable", "gstreamer_unavailable: missing %s" % (", ".join(self.gst_info.get("missing") or []) or self.gst_info.get("error")))
        if self.gst_info.get("png_encoder") == "gdkpixbuf":
            self.pipeline_uses_gdkpixbuf = True
            tail = "videoconvert ! video/x-raw,format=RGBA ! appsink name=sink emit-signals=false max-buffers=1 drop=true sync=false"
        else:
            self.pipeline_uses_gdkpixbuf = False
            tail = "videoconvert ! video/x-raw,format=RGBA ! pngenc ! appsink name=sink emit-signals=false max-buffers=1 drop=true sync=false"
        stream = self.stream
        if stream is None:
            raise BridgeError("not_authorized", "no portal stream")
        target_key = "path"
        target_val = int(stream["nodeId"])
        if stream.get("pipewireSerial") is not None and not self.force_path_target:
            target_key = "target-object"
            target_val = int(stream["pipewireSerial"])
        self.pipeline_target = target_key
        desc = "pipewiresrc fd=%d %s=%d do-timestamp=true keepalive-time=1000 ! %s" % (
            int(self.pw_fd), target_key, target_val, tail,
        )
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
        Gst.init_check(None)
        try:
            pipeline = Gst.parse_launch(desc)
        except Exception as exc:  # noqa: BLE001
            raise BridgeError("capture_unavailable", "could not build PipeWire pipeline: %s" % exc)
        if pipeline is None:
            raise BridgeError("capture_unavailable", "could not build PipeWire pipeline")
        appsink = pipeline.get_by_name("sink")
        if appsink is None:
            try:
                pipeline.set_state(Gst.State.NULL)
            except Exception:  # noqa: BLE001
                pass
            raise BridgeError("capture_unavailable", "PipeWire pipeline has no appsink")
        ret = pipeline.set_state(Gst.State.PLAYING)
        if ret == Gst.StateChangeReturn.FAILURE:
            try:
                pipeline.set_state(Gst.State.NULL)
            except Exception:  # noqa: BLE001
                pass
            raise BridgeError("capture_unavailable", "PipeWire pipeline failed to start")
        self.pipeline = pipeline
        self.appsink = appsink

    def _encode_png_gdkpixbuf(self, raw, width, height, stride, channels):
        self._require_gi()
        import gi
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf
        data = GLib = self.GLib
        if stride != width * channels:
            packed = bytearray(width * height * channels)
            row = width * channels
            for y in range(height):
                packed[y * row:(y + 1) * row] = raw[y * stride:y * stride + row]
            raw = bytes(packed)
        has_alpha = channels == 4
        try:
            pix = GdkPixbuf.Pixbuf.new_from_bytes(
                data.Bytes.new(raw), GdkPixbuf.Colorspace.RGB, has_alpha, 8,
                width, height, width * channels,
            )
            ok, buffer = pix.save_to_bufferv("png", [], [])
            if not ok or buffer is None:
                raise BridgeError("capture_unavailable", "GdkPixbuf PNG encoding failed")
            return bytes(buffer)
        except BridgeError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise BridgeError("capture_unavailable", "GdkPixbuf PNG encoding failed: %s" % exc)

    def _pull_sample(self, timeout_ns):
        sample = None
        try:
            sample = self.appsink.emit("try-pull-sample", int(timeout_ns))
        except Exception as exc:  # noqa: BLE001
            raise BridgeError("capture_unavailable", "PipeWire sample pull failed: %s" % exc)
        return sample

    def capture_frame(self, timeout_ms=4000):
        timeout_ms = _clamp_int(timeout_ms, 100, 15000)
        if not self.pw_capture_available or self.pw_fd is None:
            raise BridgeError("capture_unavailable", self.pw_error or "PipeWire capture is unavailable (no OpenPipeWireRemote fd)")
        self.last_use = time.monotonic()
        used_target_obj = False
        try:
            if self.pipeline is None and self.stream and self.stream.get("pipewireSerial") is not None and not self.force_path_target:
                used_target_obj = True
            self._ensure_pipeline()
            used_target_obj = self.pipeline_target == "target-object"
            # Discard stale queued samples so we return a current frame.
            for _ in range(4):
                stale = self._pull_sample(0)
                if stale is None:
                    break
            sample = self._pull_sample(timeout_ms * 1_000_000)
            if sample is None:
                raise BridgeError("timeout", "no PipeWire frame within %d ms" % timeout_ms)
            buf = sample.get_buffer()
            if buf is None:
                raise BridgeError("capture_unavailable", "PipeWire sample has no buffer")
            res = buf.map(self._gst_map_flags_read())
            if isinstance(res, tuple):
                ok, info = res
            else:
                ok, info = True, res
            if not ok or info is None:
                raise BridgeError("capture_unavailable", "could not map PipeWire buffer")
            try:
                data = info.data
                if not isinstance(data, (bytes, bytearray, memoryview)):
                    data = bytes(data)
                data = bytes(data)
            finally:
                try:
                    buf.unmap(info)
                except Exception:  # noqa: BLE001
                    pass
            if self.pipeline_uses_gdkpixbuf:
                caps = sample.get_caps()
                if caps is None:
                    raise BridgeError("capture_unavailable", "PipeWire sample has no caps")
                st = caps.get_structure(0)
                okw, width = st.get_int("width")
                okh, height = st.get_int("height")
                if not okw or not okh or width <= 0 or height <= 0:
                    raise BridgeError("capture_unavailable", "invalid frame dimensions from PipeWire caps")
                # GdkPixbuf needs tightly packed rows; appsink usually already is.
                png = self._encode_png_gdkpixbuf(data, width, height, width * 4, 4)
            else:
                png = data
                dims = png_dimensions(png)
                if dims is None:
                    # PNG encoder may emit metadata before the buffer; still validate.
                    raise BridgeError("capture_unavailable", "PipeWire pipeline did not return a PNG frame")
                width, height = dims
            stream = self.stream
            if stream is None:
                raise BridgeError("not_authorized", "no portal stream")
            if not aspect_matches(width, height, stream["width"], stream["height"], 0.05):
                raise BridgeError("geometry_mismatch", "captured frame %dx%d does not match stream logical size %sx%s" % (width, height, stream["width"], stream["height"]))
            self.frame_width = int(width)
            self.frame_height = int(height)
            return {
                "width": int(width),
                "height": int(height),
                "format": "png",
                "nodeId": int(stream["nodeId"]),
                "dataBase64": base64.b64encode(png).decode("ascii"),
                "byteLength": len(png),
            }
        except BridgeError as exc:
            if used_target_obj and exc.code in ("capture_unavailable", "timeout"):
                # Older pipewiresrc builds may not support target-object; retry path=<node>.
                self._close_capture_pipeline()
                self.force_path_target = True
                try:
                    self._ensure_pipeline()
                    return self.capture_frame(timeout_ms)
                except BridgeError:
                    raise exc
            if exc.code != "timeout":
                self._close_capture_pipeline()
            raise

    @staticmethod
    def _gst_map_flags_read():
        import gi
        gi.require_version("Gst", "1.0")
        from gi.repository import Gst
        Gst.init_check(None)
        return Gst.MapFlags.READ

    # ── low-level protocol helpers ───────────────────────────────────────
    def _auto_authorize(self, req, capture_only=False):
        """Authorize on first use; never auto-retry after an explicit revocation."""
        if self.session_handle is not None:
            return
        if self.revoked:
            raise BridgeError("revoked", "portal session was revoked; authorize again: %s" % (self.revoke_reason or "closed"))
        opts = {}
        if isinstance(req, dict):
            for key in ("devices", "sourceTypes", "cursorMode", "parentWindow", "persistMode", "restoreToken"):
                if key in req:
                    opts[key] = req[key]
        try:
            self.authorize(opts)
        except BridgeError as exc:
            # ScreenCast-only backends (e.g. xdp-wlr) have no RemoteDesktop.
            # For frame/capture requests without an explicit devices mask,
            # retry as capture-only instead of failing the screenshot path.
            if capture_only and exc.code == "unsupported" and "devices" not in opts:
                fallback = dict(opts)
                fallback["devices"] = 0
                self.authorize(fallback)
            else:
                raise

    def _ensure_input_session(self, req):
        # A prior capture-only authorization (devices=0) cannot inject input;
        # replace it with a fresh input authorization request.
        if self.session_handle is not None and self.devices == 0:
            self.close()
        self._auto_authorize(req, capture_only=False)

    def pointer_button_direct(self, button, down):
        try:
            code = button_code(button)
        except ValueError as exc:
            raise BridgeError("invalid_input", str(exc))
        self._button(code, bool(down))

    def keyboard_keycode_direct(self, keycode, down):
        self._require_device(DEVICE_KEYBOARD, "keyboard")
        try:
            code = int(keycode)
        except (TypeError, ValueError):
            raise BridgeError("invalid_input", "keycode must be an integer")
        if code <= 0 or code > 0xFFFF:
            raise BridgeError("invalid_input", "keycode out of range")
        self._keycode(code, bool(down))

    def keyboard_keysym_direct(self, keysym, down):
        self._require_device(DEVICE_KEYBOARD, "keyboard")
        if isinstance(keysym, str):
            text = keysym.strip()
            if len(text) == 1 and not text.isdigit():
                sym = keysym_for_char(text)
            else:
                sym = _keysym_from_name(text)
                if sym <= 0:
                    try:
                        sym = int(text, 0)
                    except ValueError:
                        raise BridgeError("invalid_input", "invalid keysym: %s" % keysym)
        else:
            try:
                sym = int(keysym)
            except (TypeError, ValueError):
                raise BridgeError("invalid_input", "keysym must be an integer or name")
        if sym <= 0:
            raise BridgeError("invalid_input", "keysym out of range")
        self._keysym(sym, bool(down))

    def dispatch(self, req):
        if not isinstance(req, dict):
            return {"ok": False, "code": "invalid_request", "message": "request must be a JSON object"}
        req_id = req.get("id")
        resp = {"ok": True}
        if req_id is not None:
            resp["id"] = req_id
        cmd = str(req.get("cmd", req.get("op", "")) or "").strip().lower()
        self.last_use = time.monotonic()
        try:
            if cmd == "ping":
                resp["version"] = VERSION
                resp["protocol"] = PROTOCOL
            elif cmd == "probe":
                resp["probe"] = probe_capabilities()
            elif cmd == "authorize":
                summary = self.authorize(req)
                resp.update(summary)
            elif cmd == "status":
                resp.update(self.session_summary())
                resp["heldButtons"] = sorted(self.held_buttons)
                resp["heldKeycodes"] = sorted(self.held_keycodes)
                resp["heldKeysyms"] = sorted(self.held_keysyms)
                resp["frameWidth"] = self.frame_width
                resp["frameHeight"] = self.frame_height
            elif cmd == "input":
                self._ensure_input_session(req)
                self.handle_action(req.get("action"), req.get("view"))
            elif cmd in ("frame", "capture"):
                self._auto_authorize(req, capture_only=True)
                frame = self.capture_frame(req.get("timeoutMs", 4000))
                resp.update(frame)
            elif cmd == "close":
                self.close()
                resp["closed"] = True
            elif cmd == "shutdown":
                self.close()
                resp["closed"] = True
                resp["shutdown"] = True
                self._stop = True
            elif cmd == "pointer_motion_absolute":
                self._ensure_input_session(req)
                self._require_device(DEVICE_POINTER, "pointer")
                stream_size = self.stream["width"], self.stream["height"]
                if req.get("view") is not None:
                    v = req.get("view") or {}
                    vx = float(v.get("x", 0.0))
                    vy = float(v.get("y", 0.0))
                    vw = float(v.get("width", stream_size[0]))
                    vh = float(v.get("height", stream_size[1]))
                    if not aspect_matches(vw, vh, stream_size[0], stream_size[1], 0.05):
                        raise BridgeError("geometry_mismatch", "view aspect does not match stream")
                    sx, sy = map_frame_to_stream(req.get("x", 0.0), req.get("y", 0.0), vx, vy, vw, vh, stream_size[0], stream_size[1])
                else:
                    sx = float(req.get("x", 0.0))
                    sy = float(req.get("y", 0.0))
                self.pointer_motion_absolute_stream(sx, sy, req.get("stream"))
            elif cmd == "pointer_button":
                self._ensure_input_session(req)
                down = req.get("down")
                if down is None and req.get("state") is not None:
                    down = int(req.get("state")) != 0
                self.pointer_button_direct(req.get("button", "left"), bool(down))
            elif cmd == "pointer_axis":
                self._ensure_input_session(req)
                self._require_device(DEVICE_POINTER, "pointer")
                if req.get("axis") is not None and req.get("steps") is not None:
                    self.pointer_axis_discrete(int(req.get("axis")), int(req.get("steps")))
                else:
                    dx = req.get("dx")
                    dy = req.get("dy")
                    if dx is None and dy is None:
                        raise BridgeError("invalid_input", "pointer_axis needs axis+steps or dx/dy")
                    self.pointer_axis_continuous(float(dx or 0.0), float(dy or 0.0))
            elif cmd == "keyboard_keycode":
                self._ensure_input_session(req)
                down = req.get("down")
                if down is None and req.get("state") is not None:
                    down = int(req.get("state")) != 0
                self.keyboard_keycode_direct(req.get("keycode"), bool(down))
            elif cmd == "keyboard_keysym":
                self._ensure_input_session(req)
                down = req.get("down")
                if down is None and req.get("state") is not None:
                    down = int(req.get("state")) != 0
                self.keyboard_keysym_direct(req.get("keysym"), bool(down))
            elif cmd == "keyboard_text":
                self._ensure_input_session(req)
                self.type_text(str(req.get("text", "") or ""))
            else:
                raise BridgeError("unknown_command", "unknown command: %s" % cmd)
        except BridgeError as exc:
            resp["ok"] = False
            resp["code"] = exc.code
            resp["message"] = exc.message
            if exc.code in ("not_authorized", "revoked"):
                resp["authorized"] = False
                if self.revoked:
                    resp["revoked"] = True
        except Exception as exc:  # noqa: BLE001
            resp["ok"] = False
            resp["code"] = "internal_error"
            resp["message"] = str(exc)
            if os.environ.get("BLOOD_DRIVE_PORTAL_DEBUG"):
                import traceback
                traceback.print_exc(file=sys.stderr)
        return resp


_KEYSYM_NAMES = {
    "enter": 0xFF0D, "return": 0xFF0D, "tab": 0xFF09, "space": 0x0020,
    "esc": 0xFF1B, "escape": 0xFF1B, "backspace": 0xFF08,
    "delete": 0xFFFF, "del": 0xFFFF, "insert": 0xFF63, "ins": 0xFF63,
    "home": 0xFF50, "end": 0xFF57, "pageup": 0xFF55, "pgup": 0xFF55,
    "pagedown": 0xFF56, "pgdn": 0xFF56, "up": 0xFF52, "down": 0xFF54,
    "left": 0xFF51, "right": 0xFF53,
    "f1": 0xFFBE, "f2": 0xFFBF, "f3": 0xFFC0, "f4": 0xFFC1,
    "f5": 0xFFC2, "f6": 0xFFC3, "f7": 0xFFC4, "f8": 0xFFC5,
    "f9": 0xFFC6, "f10": 0xFFC7, "f11": 0xFFC8, "f12": 0xFFC9,
    "ctrl": 0xFFE3, "control": 0xFFE3, "shift": 0xFFE1, "alt": 0xFFE9,
    "meta": 0xFFEB, "super": 0xFFEB, "win": 0xFFEB, "cmd": 0xFFEB,
    "escape_": 0xFF1B,
}


def _keysym_from_name(name):
    low = name.strip().lower()
    if low in _KEYSYM_NAMES:
        return _KEYSYM_NAMES[low]
    # Accept XKB/X11 names like XK_Return, Return, Escape.
    cleaned = low[3:] if low.startswith("xk_") else low
    if cleaned in _KEYSYM_NAMES:
        return _KEYSYM_NAMES[cleaned]
    # Common X11 names that differ from our normalized table.
    extra = {
        "backspace": 0xFF08, "prior": 0xFF55, "next": 0xFF56,
        "control_l": 0xFFE3, "shift_l": 0xFFE1, "alt_l": 0xFFE9,
        "super_l": 0xFFEB,
    }
    if cleaned in extra:
        return extra[cleaned]
    return 0


def _json_line(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False) + "\n"


def cmd_screenshot():
    Gio, GLib, err = load_gi()
    if Gio is None:
        sys.stderr.write("portal_bridge: PyGObject (python3-gi) unavailable: %s\n" % (err or "not installed"))
        return 2
    bridge = PortalBridge()
    try:
        results = bridge._call_request(
            IFACE_SCREENSHOT, "Screenshot",
            lambda token: GLib.Variant("(sa{sv})", ("", {
                "handle_token": _variant_s(GLib, token),
                "interactive": _variant_b(GLib, False),
            })),
            60000, "Screenshot",
        )
    except BridgeError as exc:
        if exc.code == "user_denied":
            sys.stderr.write("portal_bridge: screenshot request denied by user\n")
            return 3
        sys.stderr.write("portal_bridge: screenshot failed: %s\n" % exc.message)
        return 3
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write("portal_bridge: screenshot failed: %s\n" % exc)
        return 3
    uri = results.get("uri")
    if not isinstance(uri, str) or not uri:
        sys.stderr.write("portal_bridge: screenshot portal returned no uri\n")
        return 4
    try:
        path = _uri_to_path(uri)
        with open(path, "rb") as f:
            data = f.read()
        try:
            os.unlink(path)
        except OSError:
            pass
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write("portal_bridge: could not read screenshot file: %s\n" % exc)
        return 4
    if not data:
        sys.stderr.write("portal_bridge: screenshot file was empty\n")
        return 4
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    return 0


def cmd_probe():
    out = probe_capabilities()
    sys.stdout.write(_json_line({"ok": True, "probe": out}))
    sys.stdout.flush()
    return 0


def _drain_events(bridge, events):
    while events:
        payload = events.pop(0)
        try:
            sys.stdout.write(_json_line(payload))
            sys.stdout.flush()
        except BrokenPipeError:
            bridge._stop = True
            break


def cmd_serve():
    bridge = PortalBridge()
    events = []
    bridge.event_callback = events.append

    def handle_stop(signum, frame):
        bridge._stop = True

    try:
        signal.signal(signal.SIGTERM, handle_stop)
        signal.signal(signal.SIGINT, handle_stop)
    except Exception:  # noqa: BLE001
        pass
    inbuf = b""
    stdin_fd = sys.stdin.fileno()
    stdout = sys.stdout
    try:
        while not bridge._stop:
            bridge.pump(0)
            _drain_events(bridge, events)
            r, _, _ = select.select([stdin_fd], [], [], 0.05)
            if not r:
                continue
            try:
                chunk = os.read(stdin_fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            inbuf += chunk
            while b"\n" in inbuf and not bridge._stop:
                line, inbuf = inbuf.split(b"\n", 1)
                text = line.decode("utf-8", "replace").strip()
                if not text:
                    continue
                try:
                    req = json.loads(text)
                except Exception as exc:  # noqa: BLE001
                    sys.stdout.write(_json_line({"ok": False, "code": "invalid_json", "message": str(exc)}))
                    sys.stdout.flush()
                    continue
                resp = bridge.dispatch(req)
                sys.stdout.write(_json_line(resp))
                sys.stdout.flush()
                _drain_events(bridge, events)
    finally:
        try:
            bridge.close()
        except Exception:  # noqa: BLE001
            pass
    return 0


class _Client:
    def __init__(self, sock):
        self.sock = sock
        self.inbuf = b""
        self.outbuf = b""


def cmd_daemon(args):
    socket_path = ""
    idle_seconds = 900
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--socket" and i + 1 < len(args):
            socket_path = args[i + 1]
            i += 2
        elif a == "--idle-seconds" and i + 1 < len(args):
            try:
                idle_seconds = max(0, int(args[i + 1]))
            except ValueError:
                sys.stderr.write("portal_bridge: invalid --idle-seconds\n")
                return 2
            i += 2
        elif a in ("-h", "--help"):
            sys.stderr.write("usage: portal_bridge.py daemon --socket PATH [--idle-seconds N]\n")
            return 0
        else:
            sys.stderr.write("portal_bridge: unknown daemon option %s\n" % a)
            return 2
    if not socket_path:
        sys.stderr.write("portal_bridge: daemon requires --socket PATH\n")
        return 2
    if len(socket_path.encode("utf-8", "surrogateescape")) > 100:
        sys.stderr.write("portal_bridge: socket path is too long for AF_UNIX\n")
        return 2
    if os.path.exists(socket_path):
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            probe.settimeout(0.3)
            probe.connect(socket_path)
            # An existing daemon is already serving this socket.
            probe.close()
            return 0
        except OSError:
            try:
                os.unlink(socket_path)
            except OSError as exc:
                sys.stderr.write("portal_bridge: cannot remove stale socket %s: %s\n" % (socket_path, exc))
                return 1
        finally:
            try:
                probe.close()
            except OSError:
                pass
    bridge = PortalBridge()
    events = []
    bridge.event_callback = events.append
    stop_flag = {"stop": False}

    def handle_stop(signum, frame):
        stop_flag["stop"] = True
        bridge._stop = True

    try:
        signal.signal(signal.SIGTERM, handle_stop)
        signal.signal(signal.SIGINT, handle_stop)
    except Exception:  # noqa: BLE001
        pass
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        server.bind(socket_path)
        os.chmod(socket_path, 0o600)
    except OSError as exc:
        sys.stderr.write("portal_bridge: cannot bind %s: %s\n" % (socket_path, exc))
        try:
            server.close()
        except OSError:
            pass
        return 1
    server.listen(8)
    server.setblocking(False)
    clients = {}

    def close_client(sock):
        c = clients.pop(sock, None)
        if c is not None:
            try:
                sel.unregister(sock)
            except Exception:  # noqa: BLE001
                pass
            try:
                sock.close()
            except OSError:
                pass

    def queue_write(client, data):
        if not data:
            return
        client.outbuf += data
        try:
            sel.modify(client.sock, selectors.EVENT_READ | selectors.EVENT_WRITE, client)
        except Exception:  # noqa: BLE001
            pass
        flush_client(client)
        if client.sock not in clients:
            return
        if client.outbuf:
            try:
                sel.modify(client.sock, selectors.EVENT_READ | selectors.EVENT_WRITE, client)
            except Exception:  # noqa: BLE001
                pass
        else:
            try:
                sel.modify(client.sock, selectors.EVENT_READ, client)
            except Exception:  # noqa: BLE001
                pass

    def flush_client(client):
        while client.outbuf:
            try:
                sent = client.sock.send(client.outbuf)
            except BlockingIOError:
                return
            except OSError:
                close_client(client.sock)
                return
            if sent <= 0:
                close_client(client.sock)
                return
            client.outbuf = client.outbuf[sent:]

    import selectors
    sel = selectors.DefaultSelector()
    sel.register(server, selectors.EVENT_READ, "server")
    last_activity = time.monotonic()
    last_status_cleanup = time.monotonic()
    try:
        while not stop_flag["stop"]:
            bridge.pump(0)
            while events:
                ev = events.pop(0)
                line = _json_line(ev).encode("utf-8")
                for client in list(clients.values()):
                    queue_write(client, line)
            if idle_seconds > 0 and not clients and time.monotonic() - last_activity > idle_seconds:
                break
            try:
                ready = sel.select(0.05)
            except OSError:
                ready = []
            for key, mask in ready:
                if key.data == "server":
                    try:
                        conn, _ = server.accept()
                    except OSError:
                        continue
                    conn.setblocking(False)
                    client = _Client(conn)
                    clients[conn] = client
                    sel.register(conn, selectors.EVENT_READ, client)
                    last_activity = time.monotonic()
                    continue
                client = key.data
                if mask & selectors.EVENT_READ:
                    try:
                        chunk = client.sock.recv(65536)
                    except BlockingIOError:
                        chunk = None
                    except OSError:
                        chunk = b""
                    if chunk == b"":
                        close_client(client.sock)
                        continue
                    if chunk:
                        client.inbuf += chunk
                        last_activity = time.monotonic()
                        while b"\n" in client.inbuf:
                            line, client.inbuf = client.inbuf.split(b"\n", 1)
                            text = line.decode("utf-8", "replace").strip()
                            if not text:
                                continue
                            try:
                                req = json.loads(text)
                            except Exception as exc:  # noqa: BLE001
                                resp = {"ok": False, "code": "invalid_json", "message": str(exc)}
                            else:
                                resp = bridge.dispatch(req)
                            last_activity = time.monotonic()
                            queue_write(client, _json_line(resp).encode("utf-8"))
                            while events:
                                ev = events.pop(0)
                                ev_line = _json_line(ev).encode("utf-8")
                                for c2 in list(clients.values()):
                                    queue_write(c2, ev_line)
                            if bridge._stop:
                                stop_flag["stop"] = True
                                break
                if mask & selectors.EVENT_WRITE and client.sock in clients:
                    flush_client(client)
                    if client.sock in clients and not client.outbuf:
                        try:
                            sel.modify(client.sock, selectors.EVENT_READ, client)
                        except Exception:  # noqa: BLE001
                            pass
    finally:
        try:
            bridge.close()
        except Exception:  # noqa: BLE001
            pass
        for sock in list(clients.keys()):
            close_client(sock)
        try:
            sel.unregister(server)
        except Exception:  # noqa: BLE001
            pass
        try:
            server.close()
        except OSError:
            pass
        try:
            os.unlink(socket_path)
        except OSError:
            pass
    return 0


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        sys.stderr.write(
            "usage: portal_bridge.py <screenshot|probe|serve|daemon --socket PATH [--idle-seconds N]>\n"
        )
        return 0
    cmd = argv[1]
    if cmd == "screenshot":
        return cmd_screenshot()
    if cmd in ("probe", "--probe"):
        return cmd_probe()
    if cmd == "serve":
        return cmd_serve()
    if cmd == "daemon":
        return cmd_daemon(argv[2:])
    sys.stderr.write("portal_bridge: unknown command %s\n" % cmd)
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception as exc:  # noqa: BLE001
        sys.stderr.write("portal_bridge: %s\n" % exc)
        sys.exit(1)
