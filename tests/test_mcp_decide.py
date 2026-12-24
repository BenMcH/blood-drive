#!/usr/bin/env python3
"""Mock-provider integration tests for MCP desktop_decide.

Covers Chat Completions, Responses and Anthropic wire styles, text-only vs
screenshot attach semantics, local reply validation failures, input validation
and unconfigured-provider errors. No real provider/network calls are made.
"""
import json
import os
import shutil
import tempfile
import unittest

from test_mcp_vision import (
    MockProvider,
    McpClient,
    base_env,
    make_png,
    provider_env,
)


class DecideIntegrationTest(unittest.TestCase):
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
        d = tempfile.mkdtemp(prefix="blood-drive-decide-test-")
        self._cleanups.append((shutil.rmtree, (d,), {"ignore_errors": True}))
        return d

    def test_chat_decide_attachments_and_validation(self):
        mock = self.add_mock("chat")
        empty_bin = self.tempdir()
        path = empty_bin + ":" + os.environ.get("PATH", "")
        env = provider_env(mock.port, "chat", path)
        client = self.add_client(env)

        listed = client.request("tools/list")
        tools = {t["name"]: t for t in listed["result"]["tools"]}
        self.assertEqual(len(tools), 11)
        schema = tools["desktop_decide"]["inputSchema"]
        self.assertEqual(schema["required"], ["questions"])
        self.assertEqual(
            schema["properties"]["questions"]["items"]["properties"]["type"]["enum"],
            ["predicate", "choice", "score", "bbox"],
        )

        # Text-only: no capture, no image block, source="text".
        is_err, text, image, _ = client.call_tool("desktop_decide", {
            "text": "Settings dialog is open with dark theme",
            "questions": [
                {"name": "visible", "type": "predicate", "instructions": "Is Settings open?"},
                {"name": "theme", "type": "choice", "instructions": "Which theme?", "choices": ["dark", "light"]},
                {"name": "readability", "type": "score", "instructions": "Readability"},
            ],
        })
        self.assertFalse(is_err, text)
        self.assertIsNone(image)
        data = json.loads(text)
        self.assertEqual(data["source"], "text")
        self.assertNotIn("image", data)
        self.assertNotIn("view", data)
        self.assertEqual(data["question_count"], 3)
        self.assertEqual(data["usage"], {"input_tokens": 123, "output_tokens": 34})
        answers = {a["name"]: a for a in data["answers"]}
        self.assertEqual([a["name"] for a in data["answers"]], ["visible", "theme", "readability"])
        self.assertIs(answers["visible"]["value"], True)
        self.assertEqual(answers["visible"]["type"], "predicate")
        self.assertEqual(answers["theme"]["value"], "dark")
        self.assertEqual(answers["readability"]["value"], 0.63)
        self.assertAlmostEqual(answers["readability"]["confidence"], 0.82, places=3)
        self.assertTrue(answers["visible"]["reason"])
        self.assertNotIn("test-key", text)
        self.assertNotIn("base64", text)

        # No text => screen captured by default and bbox validated.
        is_err, text, _, _ = client.call_tool("desktop_decide", {
            "questions": [
                {"name": "save_box", "type": "bbox", "instructions": "Where is Save?"},
            ],
        })
        self.assertFalse(is_err, text)
        data = json.loads(text)
        self.assertEqual(data["source"], "capture")
        self.assertEqual(data["image"], {"width": 1280, "height": 720})
        self.assertEqual(data["view"], {"x": 0.0, "y": 0.0, "width": 1280.0, "height": 720.0})
        box = data["answers"][0]["value"]
        self.assertEqual(box, {"x": 100.0, "y": 200.0, "width": 200.0, "height": 100.0})

        # Text + include_screen:true attaches a capture.
        is_err, text, _, _ = client.call_tool("desktop_decide", {
            "text": "some context",
            "include_screen": True,
            "model": "mock-override",
            "questions": [{"name": "visible", "type": "predicate", "instructions": "Anything visible?"}],
        })
        self.assertFalse(is_err, text)
        data = json.loads(text)
        self.assertEqual(data["source"], "capture")
        self.assertEqual(data["image"]["width"], 1280)

        # Supplied PNG via image_url and image_path.
        png_b64 = __import__("base64").b64encode(make_png(1001, 501)).decode()
        data_url = "data:image/png;base64," + png_b64
        is_err, text, _, _ = client.call_tool("desktop_decide", {
            "image_url": data_url,
            "questions": [{"name": "save_box", "type": "bbox", "instructions": "Locate Save"}],
        })
        self.assertFalse(is_err, text)
        data = json.loads(text)
        self.assertEqual(data["source"], "image_url")
        self.assertEqual(data["image"], {"width": 1001, "height": 501})
        self.assertEqual(data["answers"][0]["value"]["width"], 200.0)
        png_path = os.path.join(self.tempdir(), "supplied.png")
        with open(png_path, "wb") as f:
            f.write(make_png(640, 480))
        is_err, text, _, _ = client.call_tool("desktop_decide", {
            "image_path": png_path,
            "questions": [{"name": "visible", "type": "predicate"}],
        })
        self.assertFalse(is_err, text)
        data = json.loads(text)
        self.assertEqual(data["source"], "image_path")
        self.assertEqual(data["image"], {"width": 640, "height": 480})

        # Input validation errors.
        bad_requests = [
            ({}, "questions"),
            ({"questions": []}, "1 to 8"),
            ({"questions": [{"name": "q", "type": "predicate"}] * 9}, "1 to 8"),
            ({"questions": [{"name": "q", "type": "predicate"}, {"name": "q", "type": "score"}]}, "duplicate"),
            ({"questions": [{"name": "q", "type": "nope"}]}, "type"),
            ({"questions": [{"name": "q", "type": "choice"}]}, "choices"),
            ({"questions": [{"name": "q", "type": "choice"}, {"name": "r", "type": "predicate"}]}, "choices"),
            ({"questions": [{"name": "q", "type": "predicate"}], "text": "   "}, "requires"),
            ({"questions": [{"name": "q", "type": "predicate"}], "image_path": png_path, "image_url": data_url}, "at most one"),
            ({"questions": [{"name": "q", "type": "predicate"}], "text": "x", "include_screen": "yes"}, "include_screen"),
        ]
        for args, needle in bad_requests:
            is_err, text, _, _ = client.call_tool("desktop_decide", args)
            self.assertTrue(is_err, (args, text))
            self.assertIn(needle, text, (args, text))

        # Invalid model replies are rejected locally.
        bad_replies = [
            ({"name": "badjson", "type": "predicate", "instructions": "json"}, "JSON"),
            ({"name": "truncated", "type": "predicate", "instructions": "trunc"}, "truncated"),
            ({"name": "missing", "type": "predicate"}, "answers"),
            ({"name": "badtype", "type": "predicate"}, "boolean"),
            ({"name": "badrange", "type": "score"}, "0..1"),
            ({"name": "badbbox", "type": "bbox", "instructions": "box"}, "0..1000"),
            ({"name": "badchoice", "type": "choice", "choices": ["a", "b"]}, "choice"),
        ]
        for question, needle in bad_replies:
            is_err, text, _, _ = client.call_tool("desktop_decide", {
                "text": "context",
                "questions": [question],
            })
            self.assertTrue(is_err, (question, text))
            if needle in ("JSON", "truncated"):
                self.assertIn("decide provider error", text)
            else:
                self.assertIn("invalid decide model reply", text)
            self.assertIn(needle, text)
        # A valid `missing` question still works when the reply includes it.
        is_err, text, _, _ = client.call_tool("desktop_decide", {
            "text": "context",
            "questions": [{"name": "okq", "type": "predicate"}],
        })
        self.assertFalse(is_err, text)

    def test_responses_and_anthropic_protocols(self):
        for mode, protocol, usage in [
            ("responses", "responses", {"input_tokens": 111, "output_tokens": 22}),
            ("anthropic", "anthropic", {"input_tokens": 44, "output_tokens": 11}),
        ]:
            with self.subTest(protocol=protocol):
                mock = self.add_mock(mode)
                empty_bin = self.tempdir()
                path = empty_bin + ":" + os.environ.get("PATH", "")
                env = provider_env(mock.port, mode, path, protocol=protocol)
                client = self.add_client(env)
                is_err, text, _, _ = client.call_tool("desktop_decide", {
                    "text": "text only",
                    "questions": [
                        {"name": "visible", "type": "predicate"},
                        {"name": "theme", "type": "choice", "choices": ["light", "dark"]},
                        {"name": "score", "type": "score"},
                    ],
                })
                self.assertFalse(is_err, text)
                data = json.loads(text)
                self.assertEqual(data["source"], "text")
                self.assertEqual(data["usage"], usage)
                self.assertEqual(len(data["answers"]), 3)
                # Screenshot capture path uses the same wire style.
                is_err, text, _, _ = client.call_tool("desktop_decide", {
                    "questions": [{"name": "save_box", "type": "bbox"}],
                })
                self.assertFalse(is_err, text)
                data = json.loads(text)
                self.assertEqual(data["source"], "capture")
                self.assertEqual(data["image"]["width"], 1280)
                # Truncated reply maps to isError.
                is_err, text, _, _ = client.call_tool("desktop_decide", {
                    "text": "x",
                    "questions": [{"name": "truncated", "type": "predicate"}],
                })
                self.assertTrue(is_err)
                self.assertIn("truncated", text)

    def test_unconfigured_and_http_errors(self):
        empty_bin = self.tempdir()
        env = base_env(empty_bin)
        for name in list(env.keys()):
            if name.startswith("BLOOD_DRIVE_") and name not in ("BLOOD_DRIVE_PLATFORM", "BLOOD_DRIVE_ENV_FILE"):
                del env[name]
            if name.endswith("_API_KEY"):
                del env[name]
        client = self.add_client(env)
        is_err, text, _, _ = client.call_tool("desktop_decide", {
            "text": "x",
            "questions": [{"name": "q", "type": "predicate"}],
        })
        self.assertTrue(is_err)
        self.assertIn("not configured", text)
        self.assertIn("OPENAI_API_KEY", text)

        mock = self.add_mock("chat")
        path = os.environ.get("PATH", "")
        bad_key_env = provider_env(mock.port, "chat", path, key="wrong-key")
        bad_client = self.add_client(bad_key_env)
        is_err, text, _, _ = bad_client.call_tool("desktop_decide", {
            "text": "x",
            "questions": [{"name": "q", "type": "predicate"}],
        })
        self.assertTrue(is_err)
        self.assertIn("401", text)
        self.assertNotIn("wrong-key", text)

        rate_env = provider_env(mock.port, "chat", path, key="rate-limit")
        rate_client = self.add_client(rate_env)
        is_err, text, _, _ = rate_client.call_tool("desktop_decide", {
            "text": "x",
            "questions": [{"name": "q", "type": "predicate"}],
        })
        self.assertTrue(is_err)
        self.assertIn("429", text)


if __name__ == "__main__":
    unittest.main()
