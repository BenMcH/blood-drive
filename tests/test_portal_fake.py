#!/usr/bin/env python3
"""Integration tests for portal_bridge.py against tests/fake_portal.py.

Must run inside a private D-Bus session, e.g.:
    dbus-run-session -- python3 tests/test_portal_fake.py
"""
import base64
import json
import os
import select
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
HELPER = os.path.join(ROOT, "helpers", "portal_bridge.py")
FAKE_PORTAL = os.path.join(HERE, "fake_portal.py")
TINY_PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGBgAAAABQABpfZFQAAAAABJRU5ErkJggg==")


def wait_for_portal(timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = subprocess.run(
            ["gdbus", "call", "--session", "--dest", "org.freedesktop.DBus",
             "--object-path", "/org/freedesktop/DBus", "--method",
             "org.freedesktop.DBus.NameHasOwner", "org.freedesktop.portal.Desktop"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
        )
        if "true" in r.stdout:
            return True
        time.sleep(0.05)
    return False


class FakePortalHarness:
    def __init__(self, extra_env=None):
        self.tmp = tempfile.mkdtemp(prefix="bd-portal-fake-")
        os.chmod(self.tmp, 0o700)
        self.log = os.path.join(self.tmp, "fake.log")
        self.env = os.environ.copy()
        self.env["XDG_RUNTIME_DIR"] = self.tmp
        self.env["FAKE_PORTAL_LOG"] = self.log
        self.env["FAKE_PORTAL_SCREENSHOT_PATH"] = os.path.join(self.tmp, "fake-shot.png")
        if extra_env:
            self.env.update(extra_env)
        self.proc = None

    def start(self):
        self.proc = subprocess.Popen(
            [sys.executable, FAKE_PORTAL],
            env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
        )
        if not wait_for_portal(5.0):
            err = ""
            if self.proc.poll() is not None:
                err = self.proc.stderr.read()
            self.stop()
            raise RuntimeError("fake portal did not own bus name: %s" % err)

    def stop(self):
        if self.proc is not None:
            if self.proc.poll() is None:
                self.proc.send_signal(signal.SIGTERM)
                try:
                    self.proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=2)
            try:
                err = self.proc.stderr.read()
            except Exception:  # noqa: BLE001
                err = ""
            self.proc = None
            return err
        return ""

    def log_entries(self):
        if not os.path.exists(self.log):
            return []
        with open(self.log, "r", encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def clear_log(self):
        if os.path.exists(self.log):
            os.unlink(self.log)

    def cleanup(self):
        try:
            for name in os.listdir(self.tmp):
                os.unlink(os.path.join(self.tmp, name))
            os.rmdir(self.tmp)
        except OSError:
            pass


def read_line_json(stream, timeout=10.0, skip_events=False):
    deadline = time.time() + timeout
    while time.time() < deadline:
        remaining = max(0.0, deadline - time.time())
        r, _, _ = select.select([stream], [], [], min(0.2, remaining))
        if not r:
            continue
        line = stream.readline()
        if not line:
            raise AssertionError("helper stdout closed")
        text = line.decode("utf-8").strip()
        if not text:
            continue
        obj = json.loads(text)
        if skip_events and obj.get("type") == "event":
            continue
        return obj
    raise AssertionError("timed out waiting for helper response")


def send_json(proc, obj):
    proc.stdin.write((json.dumps(obj) + "\n").encode("utf-8"))
    proc.stdin.flush()


def send_raw(proc, data):
    proc.stdin.write(data)
    proc.stdin.flush()


class FakePortalIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
            raise unittest.SkipTest("needs a private D-Bus session (run under dbus-run-session)")
        cls.harness = FakePortalHarness()
        cls.harness.start()

    @classmethod
    def tearDownClass(cls):
        err = cls.harness.stop()
        cls.harness.cleanup()
        if err:
            sys.stderr.write("fake portal stderr:\n%s\n" % err)

    def setUp(self):
        self.harness.clear_log()

    def test_probe_and_screenshot(self):
        env = self.harness.env.copy()
        out = subprocess.check_output([sys.executable, HELPER, "probe"], env=env)
        probe = json.loads(out)["probe"]
        self.assertTrue(probe["portal_owner"])
        self.assertTrue(probe["screenCast"])
        self.assertTrue(probe["remoteDesktop"])
        self.assertEqual(probe["screenCastVersion"], 5)
        self.assertEqual(probe["remoteDesktopVersion"], 2)
        self.assertEqual(probe["availableDeviceTypes"], 3)
        self.assertEqual(probe["availableSourceTypes"], 1)
        self.assertIn("errors", probe)
        shot_path = self.harness.env["FAKE_PORTAL_SCREENSHOT_PATH"]
        with open(shot_path, "wb") as f:
            f.write(TINY_PNG)
        data = subprocess.check_output([sys.executable, HELPER, "screenshot"], env=env)
        self.assertEqual(data, TINY_PNG)
        self.assertFalse(os.path.exists(shot_path), "helper should unlink the portal screenshot temp file")

    def test_serve_protocol_input_revocation_and_reauth(self):
        env = self.harness.env.copy()
        proc = subprocess.Popen(
            [sys.executable, HELPER, "serve"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
        )
        try:
            send_json(proc, {"id": 1, "cmd": "ping"})
            r = read_line_json(proc.stdout)
            self.assertTrue(r["ok"])
            self.assertEqual(r["id"], 1)
            self.assertEqual(r["protocol"], 1)

            send_json(proc, {"id": 2, "cmd": "authorize"})
            r = read_line_json(proc.stdout)
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["devices"], 3)
            self.assertEqual(len(r["streams"]), 1)
            stream = r["streams"][0]
            self.assertEqual(stream["nodeId"], 4242)
            self.assertEqual(stream["width"], 1280)
            self.assertEqual(stream["height"], 720)
            self.assertTrue(stream["hasPosition"])
            self.assertEqual((stream["x"], stream["y"]), (0, 0))
            self.assertEqual(r["restoreToken"], "fake-restore-token")
            self.assertFalse(r["pipewireCaptureAvailable"])
            self.assertIn("OpenPipeWireRemote", r["pipewireError"])

            view = {"x": 0, "y": 0, "width": 1280, "height": 720}
            send_json(proc, {"id": 3, "cmd": "input", "view": view, "action": {"name": "move", "x": 640, "y": 360}})
            self.assertTrue(read_line_json(proc.stdout)["ok"])
            send_json(proc, {"id": 4, "cmd": "input", "action": {"name": "click", "x": 320, "y": 180, "button": "right", "count": 2}})
            self.assertTrue(read_line_json(proc.stdout)["ok"])
            send_json(proc, {"id": 5, "cmd": "input", "action": {"name": "scroll", "dx": 1, "dy": -2}})
            self.assertTrue(read_line_json(proc.stdout)["ok"])
            send_json(proc, {"id": 6, "cmd": "input", "action": {"name": "type", "text": "Hi!"}})
            self.assertTrue(read_line_json(proc.stdout)["ok"])
            send_json(proc, {"id": 7, "cmd": "input", "action": {"name": "key", "key": "ctrl+l"}})
            self.assertTrue(read_line_json(proc.stdout)["ok"])
            send_json(proc, {"id": 8, "cmd": "input", "action": {"name": "type", "text": "é"}})
            self.assertTrue(read_line_json(proc.stdout)["ok"])
            send_json(proc, {"id": 9, "cmd": "keyboard_keysym", "keysym": 0xFF0D, "down": True})
            self.assertTrue(read_line_json(proc.stdout)["ok"])
            send_json(proc, {"id": 10, "cmd": "keyboard_keysym", "keysym": 0xFF0D, "down": False})
            self.assertTrue(read_line_json(proc.stdout)["ok"])
            send_json(proc, {"id": 11, "cmd": "pointer_button", "button": "left", "down": True})
            self.assertTrue(read_line_json(proc.stdout)["ok"])
            send_json(proc, {"id": 12, "cmd": "status"})
            st = read_line_json(proc.stdout)
            self.assertTrue(st["authorized"])
            self.assertEqual(st["heldButtons"], [272])
            send_json(proc, {"id": 13, "cmd": "pointer_button", "button": "left", "down": False})
            self.assertTrue(read_line_json(proc.stdout)["ok"])

            # Protocol errors are JSON and keep the session alive.
            send_raw(proc, b"{not json\n")
            bad = read_line_json(proc.stdout)
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["code"], "invalid_json")
            send_json(proc, {"id": 14, "cmd": "does-not-exist"})
            bad = read_line_json(proc.stdout)
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["code"], "unknown_command")
            send_json(proc, {"id": 15, "cmd": "input", "view": view, "action": {"name": "move", "x": 5000, "y": 10}})
            bad = read_line_json(proc.stdout)
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["code"], "out_of_bounds")

            # Portal revocation pushes an event and makes input fail closed.
            os.kill(self.harness.proc.pid, signal.SIGUSR1)
            ev = read_line_json(proc.stdout, timeout=5)
            self.assertEqual(ev.get("type"), "event")
            self.assertEqual(ev.get("event"), "revoked")
            self.assertIn("fake_usr1", ev.get("reason", ""))
            send_json(proc, {"id": 16, "cmd": "input", "action": {"name": "move", "x": 10, "y": 10}})
            bad = read_line_json(proc.stdout)
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["code"], "revoked")
            self.assertTrue(bad.get("revoked"))
            send_json(proc, {"id": 17, "cmd": "status"})
            st = read_line_json(proc.stdout)
            self.assertFalse(st["authorized"])
            self.assertTrue(st["revoked"])
            self.assertIsNone(st["sessionHandle"])

            # Fresh authorization after revocation is required and works.
            send_json(proc, {"id": 18, "cmd": "authorize"})
            r = read_line_json(proc.stdout)
            self.assertTrue(r["ok"], r)
            self.assertNotEqual(r["sessionHandle"], None)
            self.assertFalse(r["revoked"])
            send_json(proc, {"id": 19, "cmd": "close"})
            r = read_line_json(proc.stdout)
            self.assertTrue(r["closed"])
        finally:
            try:
                proc.stdin.close()
            except Exception:  # noqa: BLE001
                pass
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
            stderr = proc.stderr.read().decode("utf-8", "replace")
            self.assertEqual(stderr, "", "helper wrote diagnostics to stderr: %s" % stderr)

        entries = self.harness.log_entries()
        methods = [e["method"].split(".")[-1] for e in entries]
        self.assertEqual(methods.count("CreateSession"), 2)
        self.assertIn("SelectDevices", methods)
        self.assertIn("SelectSources", methods)
        self.assertIn("Start", methods)
        self.assertIn("OpenPipeWireRemote", methods)
        # Verify exact input call arguments.
        abs_moves = [e["args"] for e in entries if e["method"].endswith("NotifyPointerMotionAbsolute")]
        self.assertEqual(abs_moves[0][2:], [4242, 640.0, 360.0])
        buttons = [(e["args"][2], e["args"][3]) for e in entries if e["method"].endswith("NotifyPointerButton")]
        self.assertEqual(buttons[:4], [(273, 1), (273, 0), (273, 1), (273, 0)])
        axes = [(e["args"][2], e["args"][3]) for e in entries if e["method"].endswith("NotifyPointerAxisDiscrete")]
        self.assertEqual(axes, [(0, -2), (1, 1)])
        keysyms = [(e["args"][2], e["args"][3]) for e in entries if e["method"].endswith("NotifyKeyboardKeysym")]
        self.assertIn((0xE9, 1), keysyms)
        self.assertIn((0xE9, 0), keysyms)
        self.assertIn((0xFF0D, 1), keysyms)
        self.assertIn((0xFF0D, 0), keysyms)
        close_calls = [e for e in entries if e["method"].endswith("Session.Close")]
        self.assertGreaterEqual(len(close_calls), 1)

    def test_authorize_capture_only_and_input_permission(self):
        env = self.harness.env.copy()
        proc = subprocess.Popen(
            [sys.executable, HELPER, "serve"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
        )
        try:
            send_json(proc, {"id": 1, "cmd": "authorize", "devices": 0})
            r = read_line_json(proc.stdout)
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["devices"], 0)
            # An input request upgrades a capture-only session to a fresh
            # RemoteDesktop authorization instead of failing on devices=0.
            send_json(proc, {"id": 2, "cmd": "input", "view": {"x": 0, "y": 0, "width": 1280, "height": 720},
                             "action": {"name": "move", "x": 10, "y": 10}})
            ok = read_line_json(proc.stdout)
            self.assertTrue(ok["ok"], ok)
            # Explicit keyboard-only grant rejects pointer input.
            send_json(proc, {"id": 3, "cmd": "close"})
            self.assertTrue(read_line_json(proc.stdout)["closed"])
            send_json(proc, {"id": 4, "cmd": "authorize", "devices": 1})
            r = read_line_json(proc.stdout)
            self.assertTrue(r["ok"], r)
            self.assertEqual(r["devices"], 1)
            send_json(proc, {"id": 5, "cmd": "input", "action": {"name": "move", "x": 10, "y": 10}})
            bad = read_line_json(proc.stdout)
            self.assertFalse(bad["ok"])
            self.assertEqual(bad["code"], "permission_denied")
            send_json(proc, {"id": 6, "cmd": "input", "action": {"name": "type", "text": "a"}})
            self.assertTrue(read_line_json(proc.stdout)["ok"])
            send_json(proc, {"id": 7, "cmd": "close"})
            self.assertTrue(read_line_json(proc.stdout)["closed"])
        finally:
            proc.stdin.close()
            proc.wait(timeout=5)
        entries = self.harness.log_entries()
        create = [e for e in entries if e["method"].endswith("CreateSession")]
        # First session was ScreenCast-only; later sessions used RemoteDesktop.
        self.assertEqual(create[0]["method"], "org.freedesktop.portal.ScreenCast.CreateSession")
        self.assertEqual(create[1]["method"], "org.freedesktop.portal.RemoteDesktop.CreateSession")
        self.assertTrue(any(e["method"].endswith("SelectDevices") for e in entries))

    def test_daemon_persists_session_across_connections(self):
        env = self.harness.env.copy()
        sock_path = os.path.join(self.harness.tmp, "bd.sock")
        proc = subprocess.Popen(
            [sys.executable, HELPER, "daemon", "--socket", sock_path, "--idle-seconds", "20"],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        )
        try:
            deadline = time.time() + 5
            while not os.path.exists(sock_path) and time.time() < deadline:
                time.sleep(0.05)
            self.assertTrue(os.path.exists(sock_path))
            self.assertEqual(os.stat(sock_path).st_mode & 0o777, 0o600)

            def request(obj, wait_event=False):
                s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
                s.settimeout(10)
                s.connect(sock_path)
                s.sendall((json.dumps(obj) + "\n").encode("utf-8"))
                buf = b""
                while b"\n" not in buf:
                    chunk = s.recv(1024 * 1024)
                    if not chunk:
                        break
                    buf += chunk
                    if b"\n" in buf:
                        # A response may be preceded by an event line.
                        lines = [ln for ln in buf.split(b"\n") if ln.strip()]
                        for ln in lines:
                            parsed = json.loads(ln)
                            if parsed.get("type") == "event":
                                if wait_event:
                                    s.close()
                                    return parsed
                                continue
                            s.close()
                            return parsed
                s.close()
                return json.loads(buf.decode().splitlines()[0])

            self.assertTrue(request({"id": 1, "cmd": "ping"})["ok"])
            r = request({"id": 2, "cmd": "authorize"})
            self.assertTrue(r["ok"], r)
            first_session = r["sessionHandle"]
            # Separate connection reuses the same authorized session.
            r2 = request({"id": 3, "cmd": "input", "view": {"x": 0, "y": 0, "width": 1280, "height": 720},
                          "action": {"name": "move", "x": 100, "y": 200}})
            self.assertTrue(r2["ok"], r2)
            st = request({"id": 4, "cmd": "status"})
            self.assertEqual(st["sessionHandle"], first_session)
            self.assertTrue(request({"id": 5, "cmd": "shutdown"})["shutdown"])
            proc.wait(timeout=5)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
            stderr = proc.stderr.read().decode("utf-8", "replace")
            self.assertEqual(stderr, "")
            if os.path.exists(sock_path):
                os.unlink(sock_path)
        entries = self.harness.log_entries()
        self.assertEqual(len([e for e in entries if e["method"].endswith("CreateSession")]), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
