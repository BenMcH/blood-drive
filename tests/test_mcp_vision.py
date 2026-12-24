#!/usr/bin/env python3
"""End-to-end integration tests for desktop_locate / desktop_verify / OCR.

Uses a local deterministic mock HTTP provider (chat / responses / anthropic) and
the fake platform. OCR tests use a synthetic fake `tesseract` script or an empty
PATH, so no real tesseract package or network access is required.
"""
import base64
import json
import os
import select
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BINARY = os.path.join(ROOT, "blood-drive")
MOCK = os.path.join(ROOT, "scripts", "mock_vision_provider.py")


def make_png(width, height):
    """Minimal valid RGBA PNG (transparent) without external libraries."""
    raw = b"".join(b"\x00" + b"\x00" * (4 * width) for _ in range(height))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def read_line_timeout(stream, timeout=15.0):
    ready, _, _ = select.select([stream], [], [], timeout)
    if not ready:
        raise TimeoutError("timed out waiting for line")
    line = stream.readline()
    if line == "":
        raise EOFError("stream closed")
    return line


class MockProvider:
    def __init__(self, mode):
        self.proc = subprocess.Popen(
            [sys.executable, MOCK, "0", mode],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        line = read_line_timeout(self.proc.stdout, 10.0).strip()
        marker = "127.0.0.1:"
        at = line.index(marker) + len(marker)
        end = at
        while end < len(line) and line[end].isdigit():
            end += 1
        self.port = int(line[at:end])

    def close(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=3)
        if self.proc.stdout:
            self.proc.stdout.close()
        if self.proc.stderr:
            self.proc.stderr.close()


class McpClient:
    def __init__(self, env, extra_args=()):
        if not os.path.exists(BINARY):
            raise unittest.SkipTest("build ./blood-drive first")
        self.proc = subprocess.Popen(
            [BINARY, "mcp"] + list(extra_args),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
            cwd=ROOT,
        )
        self.next_id = 1

    def request(self, method, params=None, timeout=20.0):
        req = {"jsonrpc": "2.0", "id": self.next_id, "method": method}
        self.next_id += 1
        if params is not None:
            req["params"] = params
        self.proc.stdin.write(json.dumps(req) + "\n")
        self.proc.stdin.flush()
        raw = read_line_timeout(self.proc.stdout, timeout)
        return json.loads(raw)

    def call_tool(self, name, arguments):
        resp = self.request("tools/call", {"name": name, "arguments": arguments})
        result = resp.get("result", {})
        text = ""
        image = None
        for item in result.get("content", []):
            if item.get("type") == "text":
                text = item.get("text", "")
            elif item.get("type") == "image":
                image = item
        return result.get("isError", False), text, image, resp

    def close(self):
        if self.proc.poll() is None:
            try:
                self.proc.stdin.close()
            except Exception:
                pass
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.terminate()
                try:
                    self.proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self.proc.kill()
                    self.proc.wait(timeout=3)
        if self.proc.stdout:
            self.proc.stdout.close()
        if self.proc.stderr:
            self.proc.stderr.close()


def base_env(path):
    env = dict(os.environ)
    env["BLOOD_DRIVE_PLATFORM"] = "fake"
    env["BLOOD_DRIVE_ENV_FILE"] = "/nonexistent/blood-drive-test.env"
    env["PATH"] = path
    return env


def provider_env(port, mode, path, key="test-key", protocol=None):
    env = base_env(path)
    env["BLOOD_DRIVE_PROVIDER"] = "custom"
    env["BLOOD_DRIVE_BASE_URL"] = "http://127.0.0.1:%d/v1" % port
    env["BLOOD_DRIVE_MODEL"] = "mock-vision"
    env["BLOOD_DRIVE_API_KEY"] = key
    env["BLOOD_DRIVE_PROTOCOL"] = protocol or mode
    return env


def make_fake_tesseract(directory):
    script = os.path.join(directory, "tesseract")
    with open(script, "w", encoding="utf-8") as f:
        f.write(
            "#!/bin/sh\n"
            "if [ -n \"$BLOOD_DRIVE_API_KEY\" ] || [ -n \"$OPENAI_API_KEY\" ] || [ -n \"$ANTHROPIC_API_KEY\" ]; then\n"
            "  echo 'provider key leaked into OCR environment' >&2; exit 99\n"
            "fi\n"
            "case \" $* \" in\n"
            "  *\" badlang \"*) echo \"Failed loading language 'badlang'\" >&2; exit 1;;\n"
            "esac\n"
            "printf 'level\\tpage_num\\tblock_num\\tpar_num\\tline_num\\tword_num\\tleft\\ttop\\twidth\\theight\\tconf\\ttext\\n'\n"
            "printf '5\\t1\\t1\\t1\\t1\\t1\\t10\\t20\\t40\\t12\\t90\\tHello\\n'\n"
            "printf '5\\t1\\t1\\t1\\t1\\t2\\t52\\t20\\t30\\t12\\t80\\tworld\\n'\n"
            "printf '5\\t1\\t1\\t1\\t2\\t1\\t10\\t40\\t60\\t14\\t70\\tSecond line\\n'\n"
        )
    os.chmod(script, 0o755)
    return script


class VisionIntegrationTest(unittest.TestCase):
    def setUp(self):
        self._cleanups = []

    def tearDown(self):
        for fn, args, kwargs in reversed(self._cleanups):
            fn(*args, **kwargs)

    def add_mock(self, mode):
        mock = MockProvider(mode)
        self._cleanups.append((mock.close, (), {}))
        return mock

    def add_client(self, env, extra_args=()):
        client = McpClient(env, extra_args)
        self._cleanups.append((client.close, (), {}))
        return client

    def tempdir(self):
        d = tempfile.mkdtemp(prefix="blood-drive-test-")
        self._cleanups.append((shutil.rmtree, (d,), {"ignore_errors": True}))
        return d

    def test_chat_locate_verify_ocr_and_validation(self):
        mock = self.add_mock("chat")
        bin_dir = self.tempdir()
        make_fake_tesseract(bin_dir)
        path = bin_dir + ":" + os.environ.get("PATH", "")
        env = provider_env(mock.port, "chat", path)
        client = self.add_client(env, ["--allow-live"])

        init = client.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}})
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        listed = client.request("tools/list")
        tools = {t["name"]: t for t in listed["result"]["tools"]}
        self.assertEqual(len(tools), 11)
        self.assertEqual(tools["desktop_locate"]["inputSchema"]["required"], ["target"])
        self.assertEqual(tools["desktop_verify"]["inputSchema"]["required"], ["expected"])
        self.assertEqual(tools["desktop_decide"]["inputSchema"]["required"], ["questions"])
        self.assertEqual(tools["agent_run"]["inputSchema"]["required"], ["goal"])
        self.assertEqual(tools["agent_poll"]["inputSchema"]["required"], ["task_id"])
        self.assertIn("include_ocr", tools["desktop_observe"]["inputSchema"]["properties"])

        is_err, text, _, _ = client.call_tool("desktop_status", {})
        self.assertFalse(is_err)
        status = json.loads(text)
        self.assertTrue(status["ocr_available"])
        self.assertEqual(status["ocr_backend"], "tesseract")
        self.assertNotIn("test-key", text)
        self.assertNotIn("test-key", json.dumps(listed))

        png_b64 = base64.b64encode(make_png(1001, 501)).decode()
        data_url = "data:image/png;base64," + png_b64
        is_err, text, image, _ = client.call_tool("desktop_observe", {"image_url": data_url, "include_ocr": True})
        self.assertFalse(is_err)
        self.assertIsNotNone(image)
        meta = json.loads(text)
        self.assertTrue(meta["ocr_available"])
        self.assertEqual(len(meta["ocr"]), 2)
        b0 = meta["ocr"][0]
        self.assertEqual(b0["text"], "Hello world")
        self.assertEqual((b0["x"], b0["y"], b0["width"], b0["height"]), (10, 20, 72, 12))
        self.assertAlmostEqual(b0["confidence"], 0.85, places=3)
        self.assertAlmostEqual(b0["normalized"]["x"], 10.0, delta=0.2)
        self.assertAlmostEqual(b0["normalized"]["y"], 40.0, delta=0.2)
        self.assertEqual(meta["ocr"][1]["text"], "Second line")

        is_err, text, _, _ = client.call_tool("desktop_observe", {"image_url": data_url, "include_ocr": True, "ocr_lang": "badlang"})
        self.assertFalse(is_err)
        meta = json.loads(text)
        self.assertFalse(meta["ocr_available"])
        self.assertIn("language data", meta["ocr_note"])
        self.assertEqual(meta["ocr"], [])

        # Locate on fake capture, with live overlay annotation.
        is_err, text, _, _ = client.call_tool("desktop_locate", {"target": "Save", "annotate": True, "live": True})
        self.assertFalse(is_err, text)
        loc = json.loads(text)
        self.assertTrue(loc["found"])
        self.assertEqual(loc["bbox"], {"x": 128, "y": 144, "width": 256, "height": 72})
        self.assertEqual(loc["center"], {"x": 256, "y": 180})
        self.assertEqual(loc["normalized"], {"x": 100.0, "y": 200.0, "width": 200.0, "height": 100.0})
        self.assertAlmostEqual(loc["confidence"], 0.91, places=3)
        self.assertTrue(loc["annotated"])
        self.assertEqual(loc["usage"], {"input_tokens": 123, "output_tokens": 34})
        self.assertEqual(loc["source"], "capture")

        # Locate against a supplied image uses that image geometry.
        is_err, text, _, _ = client.call_tool("desktop_locate", {"target": "Save", "image_url": data_url})
        self.assertFalse(is_err, text)
        loc = json.loads(text)
        self.assertEqual(loc["bbox"], {"x": 100, "y": 100, "width": 200, "height": 50})
        self.assertEqual(loc["center"], {"x": 200, "y": 125})
        self.assertEqual(loc["source"], "image_url")

        is_err, text, _, _ = client.call_tool("desktop_locate", {"target": "missing"})
        self.assertFalse(is_err, text)
        loc = json.loads(text)
        self.assertFalse(loc["found"])
        self.assertEqual(loc["bbox"]["width"], 0)

        # Verify with OCR lines included.
        is_err, text, _, _ = client.call_tool("desktop_verify", {"expected": "Save button is visible", "include_ocr": True})
        self.assertFalse(is_err, text)
        ver = json.loads(text)
        self.assertEqual(ver["verdict"], "verified")
        self.assertAlmostEqual(ver["confidence"], 0.88, places=3)
        self.assertIn("visibly confirmed", ver["explanation"])
        self.assertEqual(ver["expected"], "Save button is visible")
        self.assertTrue(ver["ocr_available"])
        self.assertEqual(ver["ocr"][0]["text"], "Hello world")
        self.assertEqual(ver["usage"], {"input_tokens": 123, "output_tokens": 34})

        is_err, text, _, _ = client.call_tool("desktop_verify", {"expected": "Save button is not visible", "image_url": data_url})
        self.assertFalse(is_err, text)
        self.assertEqual(json.loads(text)["verdict"], "failed")

        # Failure paths return isError and never act.
        is_err, text, _, _ = client.call_tool("desktop_locate", {"target": "badjson"})
        self.assertTrue(is_err)
        self.assertIn("JSON", text)
        is_err, text, _, _ = client.call_tool("desktop_locate", {"target": "badbox"})
        self.assertTrue(is_err)
        self.assertIn("0..1000", text)
        is_err, text, _, _ = client.call_tool("desktop_locate", {"target": "truncated"})
        self.assertTrue(is_err)
        self.assertIn("truncated", text)
        is_err, text, _, _ = client.call_tool("desktop_verify", {"expected": "badverdict outcome"})
        self.assertTrue(is_err)
        self.assertIn("verdict", text)
        is_err, text, _, _ = client.call_tool("desktop_verify", {"expected": "unclear result"})
        self.assertFalse(is_err, text)
        self.assertEqual(json.loads(text)["verdict"], "uncertain")
        is_err, text, _, _ = client.call_tool("desktop_verify", {})
        self.assertTrue(is_err)
        self.assertIn("expected", text)
        is_err, text, _, _ = client.call_tool("desktop_locate", {"target": "Save", "image_path": "/tmp/no-such-file.png"})
        self.assertTrue(is_err)
        self.assertIn("image_path", text)

    def test_responses_protocol_and_ocr_unavailable(self):
        mock = self.add_mock("responses")
        empty_bin = self.tempdir()
        env = provider_env(mock.port, "responses", empty_bin)
        client = self.add_client(env)

        is_err, text, _, _ = client.call_tool("desktop_status", {})
        self.assertFalse(is_err)
        status = json.loads(text)
        self.assertFalse(status["ocr_available"])
        self.assertIn("tesseract", status["ocr_note"])

        is_err, text, _, _ = client.call_tool("desktop_observe", {"include_ocr": True})
        self.assertFalse(is_err)
        meta = json.loads(text)
        self.assertFalse(meta["ocr_available"])
        self.assertIn("tesseract", meta["ocr_note"])
        self.assertEqual(meta["ocr"], [])

        # Server without --allow-live: annotation is dry-run, not an error.
        is_err, text, _, _ = client.call_tool("desktop_locate", {"target": "Save", "annotate": True, "live": True})
        self.assertFalse(is_err, text)
        loc = json.loads(text)
        self.assertTrue(loc["found"])
        self.assertFalse(loc["annotated"])
        self.assertIn("dry-run", loc["annotation_note"])

        is_err, text, _, _ = client.call_tool("desktop_verify", {"expected": "Save button is visible", "include_ocr": True})
        self.assertFalse(is_err, text)
        ver = json.loads(text)
        self.assertEqual(ver["verdict"], "verified")
        self.assertFalse(ver["ocr_available"])
        self.assertIn("tesseract", ver["ocr_note"])
        self.assertEqual(ver["usage"], {"input_tokens": 111, "output_tokens": 22})

        is_err, text, _, _ = client.call_tool("desktop_locate", {"target": "truncated"})
        self.assertTrue(is_err)
        self.assertIn("incomplete", text)

    def test_anthropic_protocol_end_to_end(self):
        mock = self.add_mock("anthropic")
        empty_bin = self.tempdir()
        env = provider_env(mock.port, "anthropic", empty_bin, protocol="anthropic")
        client = self.add_client(env)

        is_err, text, _, _ = client.call_tool("desktop_locate", {"target": "Save"})
        self.assertFalse(is_err, text)
        loc = json.loads(text)
        self.assertTrue(loc["found"])
        self.assertEqual(loc["usage"], {"input_tokens": 44, "output_tokens": 11})

        is_err, text, _, _ = client.call_tool("desktop_verify", {"expected": "Save button is visible"})
        self.assertFalse(is_err, text)
        self.assertEqual(json.loads(text)["verdict"], "verified")

        is_err, text, _, _ = client.call_tool("desktop_locate", {"target": "truncated"})
        self.assertTrue(is_err)
        self.assertIn("truncated", text)

    def test_unconfigured_provider_and_http_errors(self):
        empty_bin = self.tempdir()
        env = base_env(empty_bin)
        for name in list(env.keys()):
            if name.startswith("BLOOD_DRIVE_") and name not in ("BLOOD_DRIVE_PLATFORM", "BLOOD_DRIVE_ENV_FILE"):
                del env[name]
            if name.endswith("_API_KEY"):
                del env[name]
        client = self.add_client(env)
        is_err, text, _, _ = client.call_tool("desktop_locate", {"target": "Save"})
        self.assertTrue(is_err)
        self.assertIn("not configured", text)
        self.assertIn("OPENAI_API_KEY", text)
        is_err, text, _, _ = client.call_tool("desktop_verify", {"expected": "Save is visible"})
        self.assertTrue(is_err)
        self.assertIn("not configured", text)
        is_err, text, _, _ = client.call_tool("desktop_locate", {})
        self.assertTrue(is_err)
        self.assertIn("target", text)

        mock = self.add_mock("chat")
        path = os.environ.get("PATH", "")
        bad_key_env = provider_env(mock.port, "chat", path, key="wrong-key")
        bad_client = self.add_client(bad_key_env)
        is_err, text, _, _ = bad_client.call_tool("desktop_locate", {"target": "Save"})
        self.assertTrue(is_err)
        self.assertIn("401", text)
        self.assertNotIn("wrong-key", text)

        rate_env = provider_env(mock.port, "chat", path, key="rate-limit")
        rate_client = self.add_client(rate_env)
        is_err, text, _, _ = rate_client.call_tool("desktop_locate", {"target": "Save"})
        self.assertTrue(is_err)
        self.assertIn("429", text)


if __name__ == "__main__":
    unittest.main()
