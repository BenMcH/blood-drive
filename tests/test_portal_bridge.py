#!/usr/bin/env python3
"""Pure/unit tests for helpers/portal_bridge.py (no D-Bus or PipeWire needed)."""
import base64
import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "helpers"))
import portal_bridge as pb  # noqa: E402

TINY_PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQABpfZFQAAAAABJRU5ErkJggg=="
TINY_PNG = base64.b64decode(TINY_PNG_B64)


class PureHelpersTest(unittest.TestCase):
    def test_scroll_steps(self):
        self.assertEqual(pb.scroll_steps(0), 0)
        self.assertEqual(pb.scroll_steps(0.2), 1)
        self.assertEqual(pb.scroll_steps(-2.4), -2)
        self.assertEqual(pb.scroll_steps(3), 3)
        self.assertEqual(pb.axis_pixels(-2), -30.0)

    def test_map_frame_to_stream_and_bounds(self):
        self.assertEqual(pb.map_frame_to_stream(0, 0, 0, 0, 1280, 720, 1280, 720), (0.0, 0.0))
        self.assertEqual(pb.map_frame_to_stream(640, 360, 0, 0, 1280, 720, 1920, 1080), (960.0, 540.0))
        # HiDPI captured frame (2560x1440) -> logical stream 1280x720.
        self.assertEqual(pb.map_frame_to_stream(1280, 720, 0, 0, 2560, 1440, 1280, 720), (640.0, 360.0))
        with self.assertRaises(pb.BridgeError) as cm:
            pb.map_frame_to_stream(-1, 10, 0, 0, 1280, 720, 1280, 720)
        self.assertEqual(cm.exception.code, "out_of_bounds")
        with self.assertRaises(pb.BridgeError):
            pb.map_frame_to_stream(1280, 10, 0, 0, 1280, 720, 1280, 720)
        with self.assertRaises(pb.BridgeError):
            pb.map_frame_to_stream(1, 1, 0, 0, 0, 720, 1280, 720)

    def test_aspect_matches(self):
        self.assertTrue(pb.aspect_matches(1280, 720, 2560, 1440))
        self.assertFalse(pb.aspect_matches(1280, 720, 1024, 768, 0.03))
        self.assertFalse(pb.aspect_matches(0, 720, 1280, 720))

    def test_key_plans_and_ascii_typing(self):
        self.assertEqual(pb.char_key_plan("a"), ("keycode", 30, False))
        self.assertEqual(pb.char_key_plan("A"), ("keycode", 30, True))
        self.assertEqual(pb.char_key_plan("!"), ("keycode", 2, True))
        self.assertEqual(pb.char_key_plan(" "), ("keycode", 57, False))
        self.assertEqual(pb.char_key_plan("\n"), ("keycode", 28, False))
        self.assertEqual(pb.char_key_plan("é"), ("keysym", 0xE9, False))
        self.assertEqual(pb.char_key_plan("中"), ("keysym", 0x01004E2D, False))
        self.assertEqual(pb.combo_plan("ctrl+l"), (["ctrl"], ("keycode", 38, False)))
        self.assertEqual(pb.combo_plan("ctrl+shift+c"), (["ctrl", "shift"], ("keycode", 46, False)))
        self.assertEqual(pb.combo_plan("shift+a"), (["shift"], ("keycode", 30, False)))
        self.assertEqual(pb.combo_plan("A"), (["shift"], ("keycode", 30, False)))
        self.assertEqual(pb.combo_plan("enter"), ([], ("keycode", 28, False)))
        self.assertEqual(pb.combo_plan("ctrl++"), (["ctrl", "shift"], ("keycode", 13, False)))
        self.assertEqual(pb.combo_plan("+"), (["shift"], ("keycode", 13, False)))
        with self.assertRaises(ValueError):
            pb.combo_plan("")
        with self.assertRaises(ValueError):
            pb.combo_plan("ctrl+nope")
        with self.assertRaises(ValueError):
            pb.text_plan("a\x00b")

    def test_button_codes(self):
        self.assertEqual(pb.button_code("left"), 272)
        self.assertEqual(pb.button_code("right"), 273)
        self.assertEqual(pb.button_code("middle"), 274)
        self.assertEqual(pb.button_code(272), 272)
        with self.assertRaises(ValueError):
            pb.button_code("side")

    def test_png_dimensions(self):
        self.assertEqual(pb.png_dimensions(TINY_PNG), (1, 1))
        self.assertIsNone(pb.png_dimensions(b"not png"))
        self.assertIsNone(pb.png_dimensions(b""))


class FakeAppsink:
    def __init__(self, samples):
        self.samples = list(samples)
        self.calls = []

    def emit(self, signal, timeout_ns):
        self.calls.append((signal, timeout_ns))
        if not self.samples:
            return None
        return self.samples.pop(0)


class FakeBuffer:
    def __init__(self, data):
        self.data = data
        self.unmapped = False

    def map(self, flags):
        return True, type("MapInfo", (), {"data": self.data})()

    def unmap(self, info):
        self.unmapped = True


class FakeSample:
    def __init__(self, data):
        self.buf = FakeBuffer(data)

    def get_buffer(self):
        return self.buf


class DispatchTest(unittest.TestCase):
    def make_bridge(self, devices=3, stream=None, notifies=None):
        bridge = pb.PortalBridge()
        bridge.session_handle = "/org/freedesktop/portal/desktop/session/test/s1"
        bridge.session_interface = pb.IFACE_REMOTEDESKTOP
        bridge.devices = devices
        bridge.stream = stream or {"nodeId": 42, "width": 1280, "height": 720, "sourceType": 1, "hasPosition": True, "x": 0, "y": 0}
        bridge.streams = [bridge.stream]
        bridge.revoked = False
        if notifies is not None:
            bridge.notifies = notifies
            def fake_notify(method, signature, *args, timeout_ms=3000):
                bridge.notifies.append((method, signature, args))
            bridge._notify = fake_notify
            # Keep device/revocation checks, but avoid bus transport.
        return bridge

    def test_handle_action_requires_session(self):
        b = pb.PortalBridge()
        with self.assertRaises(pb.BridgeError) as cm:
            b.handle_action({"name": "move", "x": 1, "y": 1})
        self.assertEqual(cm.exception.code, "not_authorized")

    def test_pointer_and_view_mapping(self):
        calls = []
        b = self.make_bridge(notifies=calls)
        # make_bridge overrode _require_session; _require_device calls _require_session and checks mask.
        b.handle_action({"name": "move", "x": 640, "y": 360}, {"x": 0, "y": 0, "width": 1280, "height": 720})
        self.assertEqual(calls[-1][0], "NotifyPointerMotionAbsolute")
        args = calls[-1][2]
        self.assertEqual(args[0], b.session_handle)
        self.assertEqual(args[2], 42)
        self.assertEqual(args[3:], (640.0, 360.0))
        # view mismatch fails closed.
        with self.assertRaises(pb.BridgeError) as cm:
            b.handle_action({"name": "move", "x": 10, "y": 10}, {"x": 0, "y": 0, "width": 800, "height": 600})
        self.assertEqual(cm.exception.code, "geometry_mismatch")
        # out of bounds fails closed.
        with self.assertRaises(pb.BridgeError) as cm:
            b.handle_action({"name": "move", "x": 1280, "y": 10}, {"x": 0, "y": 0, "width": 1280, "height": 720})
        self.assertEqual(cm.exception.code, "out_of_bounds")

    def test_click_buttons_scroll_and_release(self):
        calls = []
        b = self.make_bridge(notifies=calls)
        b.handle_action({"name": "click", "x": 10, "y": 20, "button": "right", "count": 2})
        buttons = [(c[2][2], c[2][3]) for c in calls if c[0] == "NotifyPointerButton"]
        self.assertEqual(buttons, [(273, 1), (273, 0), (273, 1), (273, 0)])
        self.assertEqual(len(b.held_buttons), 0)
        calls.clear()
        b.handle_action({"name": "scroll", "dx": 2, "dy": -3})
        axes = [(c[2][2], c[2][3]) for c in calls if c[0] == "NotifyPointerAxisDiscrete"]
        self.assertEqual(axes, [(0, -3), (1, 2)])
        calls.clear()
        b.handle_action({"name": "scroll", "dx": 0, "dy": 0})
        self.assertEqual(calls, [])

    def test_scroll_continuous_fallback(self):
        calls = []
        b = self.make_bridge(notifies=calls)
        def fake_notify(method, signature, *args, timeout_ms=3000):
            calls.append((method, args))
            if method == "NotifyPointerAxisDiscrete":
                raise pb.BridgeError("unsupported", "not supported")
        b._notify = fake_notify
        b.handle_action({"name": "scroll", "dx": 1, "dy": -2})
        self.assertEqual([c[0] for c in calls], ["NotifyPointerAxisDiscrete", "NotifyPointerAxisDiscrete", "NotifyPointerAxis"])
        self.assertEqual(calls[-1][1][2:], (15.0, -30.0))

    def test_keyboard_permission_and_typing(self):
        calls = []
        b = self.make_bridge(devices=2, notifies=calls)
        with self.assertRaises(pb.BridgeError) as cm:
            b.handle_action({"name": "type", "text": "a"})
        self.assertEqual(cm.exception.code, "permission_denied")
        b2 = self.make_bridge(devices=1, notifies=calls)
        with self.assertRaises(pb.BridgeError) as cm:
            b2.handle_action({"name": "move", "x": 1, "y": 1})
        self.assertEqual(cm.exception.code, "permission_denied")
        calls.clear()
        b = self.make_bridge(notifies=calls)
        b.handle_action({"name": "type", "text": "Hi!"})
        key_events = [(c[2][2], c[2][3]) for c in calls if c[0] == "NotifyKeyboardKeycode"]
        # Shift down, h key down/up, shift up; H key down/up; shift + 1 down/up.
        self.assertEqual(key_events[0], (42, 1))
        self.assertEqual(key_events[1], (35, 1))
        self.assertEqual(key_events[2], (35, 0))
        self.assertEqual(key_events[3], (42, 0))
        self.assertEqual(len(b.held_keycodes), 0)
        calls.clear()
        b.handle_action({"name": "type", "text": "中"})
        sym_events = [(c[0], c[2][2], c[2][3]) for c in calls if c[0] in ("NotifyKeyboardKeycode", "NotifyKeyboardKeysym")]
        self.assertEqual(sym_events, [("NotifyKeyboardKeysym", 0x01004E2D, 1), ("NotifyKeyboardKeysym", 0x01004E2D, 0)])

    def test_key_combo_and_cleanup_on_error(self):
        calls = []
        b = self.make_bridge(notifies=calls)
        b.handle_action({"name": "key", "key": "ctrl+shift+c"})
        ev = [(c[2][2], c[2][3]) for c in calls]
        self.assertIn((29, 1), ev)
        self.assertIn((42, 1), ev)
        self.assertIn((46, 1), ev)
        self.assertIn((46, 0), ev)
        self.assertEqual(ev[-1], (29, 0))
        self.assertEqual(len(b.held_keycodes), 0)
        # Error while tapping key still releases held modifiers.
        calls.clear()
        state = {"fail": True}
        def fail_notify(method, signature, *args, timeout_ms=3000):
            calls.append((method, args))
            if method == "NotifyKeyboardKeycode" and args[2] == 46 and args[3] == 1 and state["fail"]:
                state["fail"] = False
                raise pb.BridgeError("portal_error", "boom")
        b._notify = fail_notify
        with self.assertRaises(pb.BridgeError):
            b.handle_action({"name": "key", "key": "ctrl+c"})
        self.assertEqual(len(b.held_keycodes), 0)
        # Last call should release ctrl (29, 0).
        self.assertEqual(calls[-1][1][2:4], (29, 0))

    def test_drag_releases_button_on_error(self):
        calls = []
        b = self.make_bridge(notifies=calls)
        state = {"n": 0}
        def fail_move(method, signature, *args, timeout_ms=3000):
            calls.append((method, args))
            if method == "NotifyPointerMotionAbsolute":
                state["n"] += 1
                if state["n"] > 1:
                    raise pb.BridgeError("portal_error", "lost")
        b._notify = fail_move
        with self.assertRaises(pb.BridgeError):
            b.handle_action({"name": "drag", "x": 10, "y": 10, "x2": 100, "y2": 100, "duration_ms": 50})
        buttons = [(c[1][2], c[1][3]) for c in calls if c[0] == "NotifyPointerButton"]
        self.assertEqual(buttons, [(272, 1), (272, 0)])
        self.assertEqual(len(b.held_buttons), 0)

    def test_close_releases_held_inputs(self):
        calls = []
        b = self.make_bridge(notifies=calls)
        b._notify = lambda method, sig, *args, timeout_ms=3000: calls.append((method, args))
        b.held_buttons.add(272)
        b.held_keycodes.add(30)
        b.held_keysyms.add(0x61)
        # Avoid bus close; session_handle is fake but bus is None -> _close_session_quiet no-op.
        b.close()
        methods = [c[0] for c in calls]
        self.assertIn("NotifyPointerButton", methods)
        self.assertIn("NotifyKeyboardKeycode", methods)
        self.assertIn("NotifyKeyboardKeysym", methods)
        self.assertEqual(b.held_buttons, set())
        self.assertEqual(b.held_keycodes, set())
        self.assertEqual(b.held_keysyms, set())

    def test_revoked_session_rejects_input(self):
        calls = []
        b = self.make_bridge(notifies=calls)
        b._handle_session_closed("test_revoked")
        self.assertTrue(b.revoked)
        self.assertIsNone(b.session_handle)
        with self.assertRaises(pb.BridgeError) as cm:
            b.handle_action({"name": "move", "x": 1, "y": 1})
        self.assertEqual(cm.exception.code, "revoked")
        resp = b.dispatch({"id": 9, "cmd": "input", "action": {"name": "move", "x": 1, "y": 1}})
        self.assertFalse(resp["ok"])
        self.assertEqual(resp["code"], "revoked")
        self.assertTrue(resp.get("revoked"))

    def test_frame_capture_with_fake_appsink(self):
        b = self.make_bridge(notifies=[])
        b.stream = {"nodeId": 42, "width": 1, "height": 1, "sourceType": 1, "hasPosition": True, "x": 0, "y": 0}
        b.pw_capture_available = True
        b.pw_fd = 0
        b.pipeline = object()
        b.appsink = FakeAppsink([None, FakeSample(TINY_PNG)])
        b.pipeline_uses_gdkpixbuf = False
        b._ensure_pipeline = lambda: None
        b._gst_map_flags_read = lambda: 0
        frame = b.capture_frame(500)
        self.assertEqual(frame["width"], 1)
        self.assertEqual(frame["height"], 1)
        self.assertEqual(frame["format"], "png")
        self.assertEqual(frame["nodeId"], 42)
        self.assertEqual(base64.b64decode(frame["dataBase64"]), TINY_PNG)
        # The 0-timeout stale drain consumed one None, then timeout pull returned sample.
        self.assertEqual(b.appsink.calls[0][1], 0)

    def test_frame_capture_timeout_and_aspect_mismatch(self):
        b = self.make_bridge(notifies=[])
        b.stream = {"nodeId": 42, "width": 1, "height": 1, "sourceType": 1, "hasPosition": True, "x": 0, "y": 0}
        b.pw_capture_available = True
        b.pw_fd = 0
        b.pipeline = object()
        b.appsink = FakeAppsink([])
        b.pipeline_uses_gdkpixbuf = False
        b._ensure_pipeline = lambda: None
        b._gst_map_flags_read = lambda: 0
        with self.assertRaises(pb.BridgeError) as cm:
            b.capture_frame(500)
        self.assertEqual(cm.exception.code, "timeout")
        # Aspect mismatch between captured PNG (1:1) and stream (16:9) is rejected.
        b2 = self.make_bridge(notifies=[])
        b2.pw_capture_available = True
        b2.pw_fd = 0
        b2.pipeline = object()
        b2.appsink = FakeAppsink([None, FakeSample(TINY_PNG)])
        b2.pipeline_uses_gdkpixbuf = False
        b2._ensure_pipeline = lambda: None
        b2._gst_map_flags_read = lambda: 0
        with self.assertRaises(pb.BridgeError) as cm:
            b2.capture_frame(500)
        self.assertEqual(cm.exception.code, "geometry_mismatch")

    def test_capture_unavailable_is_clear_error(self):
        b = self.make_bridge(notifies=[])
        b.pw_capture_available = False
        b.pw_error = "gstreamer_unavailable: missing pipewiresrc"
        b._auto_authorize = lambda req, capture_only=False: None
        resp = b.dispatch({"id": 4, "cmd": "frame"})
        self.assertFalse(resp["ok"])
        self.assertEqual(resp["code"], "capture_unavailable")
        self.assertIn("gstreamer_unavailable", resp["message"])

    def test_protocol_dispatch_validation(self):
        b = self.make_bridge(notifies=[])
        b._auto_authorize = lambda req, capture_only=False: None
        resp = b.dispatch({"id": 1, "cmd": "nope"})
        self.assertFalse(resp["ok"])
        self.assertEqual(resp["code"], "unknown_command")
        self.assertEqual(resp["id"], 1)
        resp = b.dispatch({"id": 2, "cmd": "ping"})
        self.assertTrue(resp["ok"])
        self.assertEqual(resp["protocol"], pb.PROTOCOL)
        resp = b.dispatch([1, 2, 3])
        self.assertFalse(resp["ok"])
        self.assertEqual(resp["code"], "invalid_request")
        # Low-level button and keysym commands.
        calls = []
        b._notify = lambda method, sig, *args, timeout_ms=3000: calls.append((method, args))
        resp = b.dispatch({"id": 3, "cmd": "pointer_button", "button": "left", "down": True})
        self.assertTrue(resp["ok"])
        self.assertEqual(calls[-1][1][2:4], (272, 1))
        self.assertIn(272, b.held_buttons)
        resp = b.dispatch({"id": 4, "cmd": "keyboard_keysym", "keysym": 0xFF0D, "down": True})
        self.assertTrue(resp["ok"])
        self.assertEqual(calls[-1][1][2:4], (0xFF0D, 1))
        self.assertIn(0xFF0D, b.held_keysyms)
        resp = b.dispatch({"id": 5, "cmd": "keyboard_keycode", "keycode": 30, "state": 0})
        self.assertTrue(resp["ok"])
        self.assertEqual(calls[-1][1][2:4], (30, 0))

    def test_probe_does_not_require_desktop(self):
        p = pb.probe_capabilities()
        self.assertIn("pygobject", p)
        self.assertIn("gst", p)
        self.assertIn("pipewireCaptureAvailable", p)
        self.assertEqual(p["protocol"], pb.PROTOCOL)


if __name__ == "__main__":
    unittest.main(verbosity=2)
