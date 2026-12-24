#!/usr/bin/env python3
"""Minimal xdg-desktop-portal bridge for blood-drive.

Currently supports:
  screenshot  - take a screenshot through org.freedesktop.portal.Screenshot and
                write raw PNG bytes to stdout (permission dialog may appear).

Requires python3-gi and a running xdg-desktop-portal on the session bus.
"""
import os
import random
import sys
import time
import urllib.parse


def load_gi():
    try:
        import gi
        gi.require_version("Gio", "2.0")
        gi.require_version("GLib", "2.0")
        from gi.repository import Gio, GLib
        return Gio, GLib
    except Exception as exc:
        sys.stderr.write("portal_bridge: PyGObject (python3-gi) unavailable: %s\n" % exc)
        return None, None


def portal_call(bus, Gio, GLib, iface, method, params, timeout_ms=60000):
    token = "bd%08x" % random.getrandbits(32)
    sender = bus.get_unique_name().lstrip(":").replace(".", "_")
    request_path = "/org/freedesktop/portal/desktop/request/%s/%s" % (sender, token)
    main_loop = GLib.MainLoop()
    state = {"done": False, "code": 1, "results": {}}

    def on_response(conn, sender_name, object_path, interface_name, signal_name, params):
        if object_path == request_path:
            try:
                code, results = params.unpack()
                state["code"] = int(code)
                state["results"] = results
            except Exception:
                pass
            state["done"] = True
            main_loop.quit()

    sub = bus.signal_subscribe(
        "org.freedesktop.portal.Desktop",
        "org.freedesktop.portal.Request",
        "Response",
        request_path,
        None,
        Gio.DBusSignalFlags.NONE,
        on_response,
    )
    try:
        opts = dict(params[1]) if len(params) > 1 else {}
        opts["handle_token"] = token
        # The screenshot portal takes (parent_window s, options a{sv}).
        bus.call_sync(
            "org.freedesktop.portal.Desktop",
            "/org/freedesktop/portal/desktop",
            iface,
            method,
            GLib.Variant("(sa{sv})", (params[0], opts)),
            None,
            Gio.DBusCallFlags.NONE,
            10000,
            None,
        )
    finally:
        pass
    deadline = time.time() + timeout_ms / 1000.0
    ctx = GLib.MainContext.default()
    while not state["done"] and time.time() < deadline:
        while ctx.iteration(False):
            pass
        if not state["done"]:
            time.sleep(0.02)
    bus.signal_unsubscribe(sub)
    if not state["done"]:
        raise RuntimeError("portal request timed out")
    return state["code"], state["results"]


def cmd_screenshot():
    Gio, GLib = load_gi()
    if Gio is None:
        return 2
    bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
    code, results = portal_call(
        bus,
        Gio,
        GLib,
        "org.freedesktop.portal.Screenshot",
        "Screenshot",
        ("", {"interactive": GLib.Variant("b", False)}),
    )
    if code != 0:
        sys.stderr.write("portal_bridge: screenshot request denied or failed (code %d)\n" % code)
        return 3
    uri = results.get("uri")
    if isinstance(uri, GLib.Variant):
        uri = uri.unpack()
    if not uri:
        sys.stderr.write("portal_bridge: screenshot portal returned no uri\n")
        return 4
    parsed = urllib.parse.urlparse(uri)
    path = urllib.parse.unquote(parsed.path)
    with open(path, "rb") as f:
        data = f.read()
    try:
        os.unlink(path)
    except OSError:
        pass
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()
    return 0


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        sys.stderr.write("usage: portal_bridge.py screenshot\n")
        return 0
    if argv[1] == "screenshot":
        return cmd_screenshot()
    sys.stderr.write("portal_bridge: unknown command %s\n" % argv[1])
    return 2


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except Exception as exc:
        sys.stderr.write("portal_bridge: %s\n" % exc)
        sys.exit(1)
