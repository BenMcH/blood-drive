#!/usr/bin/env python3
"""Minimal fake xdg-desktop-portal for protocol/input tests (D-Bus session)."""
import json
import os
import sys
import time

import gi
gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib

PORTAL_BUS = "org.freedesktop.portal.Desktop"
PORTAL_PATH = "/org/freedesktop/portal/desktop"
IFACE_SC = "org.freedesktop.portal.ScreenCast"
IFACE_RD = "org.freedesktop.portal.RemoteDesktop"
IFACE_SESSION = "org.freedesktop.portal.Session"
IFACE_REQUEST = "org.freedesktop.portal.Request"
IFACE_SCREENSHOT = "org.freedesktop.portal.Screenshot"

PROPS_SC = {
    "version": GLib.Variant("u", 5),
    "AvailableSourceTypes": GLib.Variant("u", 1),
    "AvailableCursorModes": GLib.Variant("u", 7),
}
PROPS_RD = {
    "version": GLib.Variant("u", 2),
    "AvailableDeviceTypes": GLib.Variant("u", 3),
}

SC_XML = """
<node>
  <interface name="org.freedesktop.portal.ScreenCast">
    <method name="CreateSession">
      <arg type="a{sv}" direction="in"/>
      <arg type="o" direction="out"/>
    </method>
    <method name="SelectSources">
      <arg type="o" direction="in"/>
      <arg type="a{sv}" direction="in"/>
      <arg type="o" direction="out"/>
    </method>
    <method name="Start">
      <arg type="o" direction="in"/>
      <arg type="s" direction="in"/>
      <arg type="a{sv}" direction="in"/>
      <arg type="o" direction="out"/>
    </method>
    <method name="OpenPipeWireRemote">
      <arg type="o" direction="in"/>
      <arg type="a{sv}" direction="in"/>
      <arg type="h" direction="out"/>
    </method>
    <property name="version" type="u" access="read"/>
    <property name="AvailableSourceTypes" type="u" access="read"/>
    <property name="AvailableCursorModes" type="u" access="read"/>
  </interface>
</node>
"""

RD_XML = """
<node>
  <interface name="org.freedesktop.portal.RemoteDesktop">
    <method name="CreateSession">
      <arg type="a{sv}" direction="in"/>
      <arg type="o" direction="out"/>
    </method>
    <method name="SelectDevices">
      <arg type="o" direction="in"/>
      <arg type="a{sv}" direction="in"/>
      <arg type="o" direction="out"/>
    </method>
    <method name="Start">
      <arg type="o" direction="in"/>
      <arg type="s" direction="in"/>
      <arg type="a{sv}" direction="in"/>
      <arg type="o" direction="out"/>
    </method>
    <method name="NotifyPointerMotion">
      <arg type="o" direction="in"/><arg type="a{sv}" direction="in"/>
      <arg type="d" direction="in"/><arg type="d" direction="in"/>
    </method>
    <method name="NotifyPointerMotionAbsolute">
      <arg type="o" direction="in"/><arg type="a{sv}" direction="in"/>
      <arg type="u" direction="in"/><arg type="d" direction="in"/><arg type="d" direction="in"/>
    </method>
    <method name="NotifyPointerButton">
      <arg type="o" direction="in"/><arg type="a{sv}" direction="in"/>
      <arg type="i" direction="in"/><arg type="u" direction="in"/>
    </method>
    <method name="NotifyPointerAxis">
      <arg type="o" direction="in"/><arg type="a{sv}" direction="in"/>
      <arg type="d" direction="in"/><arg type="d" direction="in"/>
    </method>
    <method name="NotifyPointerAxisDiscrete">
      <arg type="o" direction="in"/><arg type="a{sv}" direction="in"/>
      <arg type="u" direction="in"/><arg type="i" direction="in"/>
    </method>
    <method name="NotifyKeyboardKeycode">
      <arg type="o" direction="in"/><arg type="a{sv}" direction="in"/>
      <arg type="i" direction="in"/><arg type="u" direction="in"/>
    </method>
    <method name="NotifyKeyboardKeysym">
      <arg type="o" direction="in"/><arg type="a{sv}" direction="in"/>
      <arg type="i" direction="in"/><arg type="u" direction="in"/>
    </method>
    <property name="version" type="u" access="read"/>
    <property name="AvailableDeviceTypes" type="u" access="read"/>
  </interface>
</node>
"""

SCREENSHOT_XML = """
<node>
  <interface name="org.freedesktop.portal.Screenshot">
    <method name="Screenshot">
      <arg type="s" direction="in"/><arg type="a{sv}" direction="in"/>
      <arg type="o" direction="out"/>
    </method>
  </interface>
</node>
"""

SESSION_XML = """
<node>
  <interface name="org.freedesktop.portal.Session">
    <method name="Close"/>
  </interface>
</node>
"""


def log_event(entry):
    path = os.environ.get("FAKE_PORTAL_LOG", "")
    if not path:
        return
    entry["at"] = time.time()
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")
        f.flush()


class FakePortal:
    def __init__(self):
        self.conn = None
        self.sessions = {}
        self.session_regs = {}
        self.closed_emitted = set()
        self.start_delay_ms = int(os.environ.get("FAKE_PORTAL_START_DELAY_MS", "10"))
        self.granted_devices = int(os.environ.get("FAKE_PORTAL_GRANT_DEVICES", "3"))
        self.node_id = int(os.environ.get("FAKE_PORTAL_NODE_ID", "4242"))
        self.pw_serial = os.environ.get("FAKE_PORTAL_PW_SERIAL", "")
        self.close_after_ms = int(os.environ.get("FAKE_PORTAL_CLOSE_AFTER_MS", "0"))

    def emit_response(self, path, code, results):
        try:
            self.conn.emit_signal(
                None, path, IFACE_REQUEST, "Response",
                GLib.Variant("(ua{sv})", (int(code), results)),
            )
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write("fake_portal emit_response error: %s\n" % exc)

    def session_path(self, sender, token):
        s = sender.lstrip(":").replace(".", "_")
        return "%s/session/%s/%s" % (PORTAL_PATH, s, token)

    def request_path(self, sender, token):
        s = sender.lstrip(":").replace(".", "_")
        return "%s/request/%s/%s" % (PORTAL_PATH, s, token)

    def ensure_session_object(self, path):
        if path in self.session_regs:
            return
        info = Gio.DBusNodeInfo.new_for_xml(SESSION_XML).interfaces[0]

        def on_call(conn, sender, object_path, interface_name, method_name, params, invocation):
            log_event({"method": interface_name + "." + method_name, "path": object_path})
            if method_name == "Close":
                invocation.return_value(None)
            else:
                invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method_name)

        reg = self.conn.register_object(path, info, on_call, None, None)
        self.session_regs[path] = reg

    def emit_closed(self, session_path, reason="fake_closed"):
        if session_path in self.closed_emitted:
            return False
        self.closed_emitted.add(session_path)
        try:
            self.conn.emit_signal(
                None, session_path, IFACE_SESSION, "Closed",
                GLib.Variant("(a{sv})", ({"reason": GLib.Variant("s", reason)},)),
            )
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write("fake_portal emit_closed error: %s\n" % exc)
        return False

    def schedule_start_close(self, session_path):
        if self.close_after_ms > 0:
            GLib.timeout_add(self.close_after_ms, self.emit_closed, session_path, "fake_timeout")

    def on_method(self, conn, sender, object_path, interface_name, method_name, params, invocation):
        try:
            args = params.unpack() if params is not None else ()
        except Exception:  # noqa: BLE001
            args = ()
        log_event({
            "method": interface_name + "." + method_name,
            "path": object_path,
            "sender": sender,
            "args": [self._jsonable(a) for a in args],
        })
        try:
            if method_name == "CreateSession":
                opts = args[0] if args else {}
                handle_token = str(opts.get("handle_token", "bd_req"))
                session_token = str(opts.get("session_handle_token", "bd_sess"))
                req_path = self.request_path(sender, handle_token)
                spath = self.session_path(sender, session_token)
                self.sessions[spath] = {"devices": 0, "sources": 0, "cursor": None}
                self.ensure_session_object(spath)
                invocation.return_value(GLib.Variant("(o)", (req_path,)))
                def reply():
                    self.emit_response(req_path, 0, {
                        "session_handle": GLib.Variant("o", spath),
                    })
                    return False
                GLib.timeout_add(self.start_delay_ms, reply)
                return
            if method_name == "SelectDevices":
                spath, opts = args[0], args[1]
                sess = self.sessions.setdefault(spath, {})
                sess["devices"] = int(opts.get("types", 0)) & self.granted_devices
                req_path = self.request_path(sender, str(opts.get("handle_token", "bd_req")))
                invocation.return_value(GLib.Variant("(o)", (req_path,)))
                GLib.timeout_add(self.start_delay_ms, self.emit_response, req_path, 0, {})
                return
            if method_name == "SelectSources":
                spath, opts = args[0], args[1]
                sess = self.sessions.setdefault(spath, {})
                sess["sources"] = int(opts.get("types", 1))
                sess["cursor"] = opts.get("cursor_mode")
                req_path = self.request_path(sender, str(opts.get("handle_token", "bd_req")))
                invocation.return_value(GLib.Variant("(o)", (req_path,)))
                GLib.timeout_add(self.start_delay_ms, self.emit_response, req_path, 0, {})
                return
            if method_name == "Start":
                spath, parent, opts = args[0], args[1], args[2]
                sess = self.sessions.get(spath, {})
                req_path = self.request_path(sender, str(opts.get("handle_token", "bd_req")))
                invocation.return_value(GLib.Variant("(o)", (req_path,)))
                devices = int(sess.get("devices", 0) or 0)
                stype = int(os.environ.get("FAKE_PORTAL_SOURCE_TYPE", "1"))
                width = int(os.environ.get("FAKE_PORTAL_WIDTH", "1280"))
                height = int(os.environ.get("FAKE_PORTAL_HEIGHT", "720"))
                pos = os.environ.get("FAKE_PORTAL_POSITION", "0,0")
                px, py = [int(x) for x in pos.split(",")]
                props = {
                    "position": GLib.Variant("(ii)", (px, py)),
                    "size": GLib.Variant("(ii)", (width, height)),
                    "source_type": GLib.Variant("u", stype),
                    "id": GLib.Variant("s", "fake-monitor"),
                }
                if self.pw_serial:
                    props["pipewire-serial"] = GLib.Variant("t", int(self.pw_serial))
                results = {
                    "streams": GLib.Variant("a(ua{sv})", [(self.node_id, props)]),
                    "devices": GLib.Variant("u", devices),
                    "restore_token": GLib.Variant("s", "fake-restore-token"),
                }
                def reply():
                    self.emit_response(req_path, 0, results)
                    if spath:
                        self.schedule_start_close(spath)
                    return False
                GLib.timeout_add(self.start_delay_ms, reply)
                return
            if method_name == "OpenPipeWireRemote":
                invocation.return_dbus_error("org.freedesktop.DBus.Error.NotSupported", "fake portal has no PipeWire")
                return
            if method_name == "Screenshot":
                out_path = os.environ.get("FAKE_PORTAL_SCREENSHOT_PATH", "")
                if not out_path:
                    invocation.return_dbus_error("org.freedesktop.DBus.Error.Failed", "fake screenshot not configured")
                    return
                parent, opts = args[0], args[1]
                req_path = self.request_path(sender, str(opts.get("handle_token", "bd_req")))
                invocation.return_value(GLib.Variant("(o)", (req_path,)))
                GLib.timeout_add(self.start_delay_ms, self.emit_response, req_path, 0, {
                    "uri": GLib.Variant("s", "file://" + out_path),
                })
                return
            if method_name == "Close":
                invocation.return_value(None)
                return
            if method_name.startswith("Notify"):
                invocation.return_value(None)
                return
            invocation.return_dbus_error("org.freedesktop.DBus.Error.UnknownMethod", method_name)
        except Exception as exc:  # noqa: BLE001
            sys.stderr.write("fake_portal handler error %s: %s\n" % (method_name, exc))
            try:
                invocation.return_dbus_error("org.freedesktop.DBus.Error.Failed", str(exc))
            except Exception:  # noqa: BLE001
                pass

    @staticmethod
    def _jsonable(v):
        if isinstance(v, dict):
            return {str(k): FakePortal._jsonable(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [FakePortal._jsonable(x) for x in v]
        if isinstance(v, (bytes, bytearray)):
            return list(v)
        return v

    def on_get_property(self, conn, sender, object_path, interface_name, property_name):
        table = PROPS_SC if interface_name == IFACE_SC else PROPS_RD
        if property_name in table:
            return table[property_name]
        return None

    def on_bus_acquired(self, conn, name):
        self.conn = conn
        by_name = {}
        for xml in (SC_XML, RD_XML, SCREENSHOT_XML):
            for iface in Gio.DBusNodeInfo.new_for_xml(xml).interfaces:
                by_name[iface.name] = iface
        for iface in (IFACE_SC, IFACE_RD, IFACE_SCREENSHOT):
            conn.register_object(PORTAL_PATH, by_name[iface], self.on_method, self.on_get_property, None)

    def on_name_lost(self, conn, name):
        sys.stderr.write("fake_portal: could not own bus name\n")
        sys.exit(1)


def main():
    loop = GLib.MainLoop()
    portal = FakePortal()

    def on_sig(signum, frame):
        loop.quit()

    import signal
    signal.signal(signal.SIGTERM, on_sig)
    signal.signal(signal.SIGINT, on_sig)
    Gio.bus_own_name(
        Gio.BusType.SESSION, PORTAL_BUS, Gio.BusNameOwnerFlags.NONE,
        portal.on_bus_acquired, None, portal.on_name_lost,
    )
    # A tiny control socket is overkill; tests trigger revocation by SIGUSR1
    # for the most recently created session.
    def on_usr1(signum, frame):
        if portal.sessions:
            last = list(portal.sessions.keys())[-1]
            portal.emit_closed(last, "fake_usr1")

    try:
        signal.signal(signal.SIGUSR1, on_usr1)
    except Exception:  # noqa: BLE001
        pass
    loop.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
