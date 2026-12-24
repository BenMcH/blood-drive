#!/usr/bin/env python3
"""Integration tests for MCP async agent_run / agent_poll tasks.

Uses the fake desktop backend, the deterministic mock provider and a private
temporary task directory. Covers dry-run/guide-only completion, live approval
policy behavior, provider-config failure, validation/traversal/symlink refusal,
private permissions, redaction and stale cleanup.
"""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from test_mcp_vision import McpClient, make_png, read_line_timeout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
MOCK_PROVIDER = os.path.join(ROOT, "scripts", "mock_provider.py")


class AgentMock:
    def __init__(self):
        self.proc = subprocess.Popen(
            [sys.executable, MOCK_PROVIDER, "0", "chat"],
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


def make_env(state_home, port=None, approval=None, ttl=None):
    env = {}
    for k, v in os.environ.items():
        if k.startswith("BLOOD_DRIVE_") or k.endswith("_API_KEY"):
            continue
        if k in ("OPENAI_BASE_URL", "OPENAI_MODEL", "OPENCODE_MODEL", "ANTHROPIC_MODEL",
                 "DEEPSEEK_MODEL", "GEMINI_MODEL", "OPENROUTER_MODEL", "OLLAMA_HOST",
                 "LMSTUDIO_HOST", "OLLAMA_API_KEY", "LMSTUDIO_API_KEY"):
            continue
        env[k] = v
    env["PATH"] = os.environ.get("PATH", "/usr/bin:/bin")
    env["HOME"] = state_home
    env["XDG_STATE_HOME"] = state_home
    env["BLOOD_DRIVE_PLATFORM"] = "fake"
    env["BLOOD_DRIVE_ENV_FILE"] = os.path.join(state_home, "no-such.env")
    if ttl is not None:
        env["BLOOD_DRIVE_TASK_TTL_SECONDS"] = str(ttl)
    if approval is not None:
        env["BLOOD_DRIVE_APPROVAL"] = approval
    if port is not None:
        env["BLOOD_DRIVE_PROVIDER"] = "custom"
        env["BLOOD_DRIVE_BASE_URL"] = "http://127.0.0.1:%d/v1" % port
        env["BLOOD_DRIVE_MODEL"] = "mock-vision"
        env["BLOOD_DRIVE_API_KEY"] = "test-key"
        env["BLOOD_DRIVE_PROTOCOL"] = "chat"
    return env


class AgentTaskIntegrationTest(unittest.TestCase):
    def setUp(self):
        self._cleanups = []

    def tearDown(self):
        for fn, args, kwargs in reversed(self._cleanups):
            fn(*args, **kwargs)

    def tempdir(self):
        d = tempfile.mkdtemp(prefix="blood-drive-task-test-")
        self._cleanups.append((shutil.rmtree, (d,), {"ignore_errors": True}))
        return d

    def add_mock(self):
        mock = AgentMock()
        self._cleanups.append((mock.close, (), {}))
        return mock

    def add_client(self, env, extra_args=()):
        client = McpClient(env, extra_args)
        self._cleanups.append((client.close, (), {}))
        client.request("initialize", {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "task-test", "version": "1"},
        })
        return client

    def poll_until_terminal(self, client, task_id, timeout=15.0):
        deadline = time.time() + timeout
        last = None
        while time.time() < deadline:
            is_err, text, _, _ = client.call_tool("agent_poll", {"task_id": task_id})
            self.assertFalse(is_err, text)
            last = json.loads(text)
            if last["status"] in ("done", "failed", "stopped"):
                return last
            time.sleep(0.05)
        self.fail("task did not finish: %r" % (last,))

    def test_dry_run_task_permissions_redaction_and_validation(self):
        mock = self.add_mock()
        state_home = self.tempdir()
        env = make_env(state_home, port=mock.port)
        client = self.add_client(env)

        listed = client.request("tools/list")
        tools = {t["name"]: t for t in listed["result"]["tools"]}
        self.assertEqual(len(tools), 11)
        self.assertEqual(tools["agent_run"]["inputSchema"]["required"], ["goal"])
        self.assertEqual(tools["agent_poll"]["inputSchema"]["required"], ["task_id"])

        is_err, text, _, _ = client.call_tool("agent_run", {
            "goal": "click the center button sk-1234567890abcdef",
            "max_steps": 2,
        })
        self.assertFalse(is_err, text)
        started = json.loads(text)
        task_id = started["task_id"]
        self.assertRegex(task_id, r"^[a-z0-9-]{8,80}$")
        self.assertEqual(started["status"], "queued")
        self.assertIs(started["dry_run"], True)
        self.assertIs(started["guide_only"], False)
        self.assertEqual(started["max_steps"], 2)
        self.assertGreater(started["created_ns"], 0)
        self.assertNotIn("test-key", text)
        self.assertNotIn("sk-1234567890abcdef", text)

        final = self.poll_until_terminal(client, task_id)
        self.assertEqual(final["status"], "done", final)
        self.assertEqual(final["exit_code"], 0)
        self.assertIs(final["dry_run"], True)
        self.assertEqual(final["step"], 1)
        self.assertEqual(final["goal"].find("sk-1234567890abcdef"), -1)
        self.assertIn("click(500,500 left)", final["actions"])
        self.assertIn("dry-run complete", final["summary"])
        self.assertIn("dry-run complete", final["log_tail"])
        self.assertEqual(final["usage"], {"input_tokens": 123, "output_tokens": 45})
        serialized = json.dumps(final)
        self.assertNotIn("test-key", serialized)
        self.assertNotIn("sk-1234567890abcdef", serialized)
        self.assertNotIn("iVBOR", serialized)
        self.assertNotIn("data:image", serialized)
        # Task files are private and the task directory is 0700.
        task_root = os.path.join(state_home, "blood-drive", "tasks")
        state_path = os.path.join(task_root, task_id + ".json")
        log_path = os.path.join(task_root, task_id + ".log")
        self.assertTrue(os.path.isfile(state_path))
        self.assertTrue(os.path.isfile(log_path))
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(task_root).st_mode) & 0o077, 0)
            self.assertEqual(stat.S_IMODE(os.stat(state_path).st_mode) & 0o077, 0)
            self.assertEqual(stat.S_IMODE(os.stat(log_path).st_mode) & 0o077, 0)
        with open(log_path, "r", encoding="utf-8") as f:
            log_text = f.read()
        self.assertNotIn("test-key", log_text)
        self.assertNotIn("sk-1234567890abcdef", log_text)

        # Validation errors never start tasks.
        bad_runs = [
            ({}, "goal"),
            ({"goal": "   "}, "empty"),
            ({"goal": "x", "max_steps": 0}, "1..100"),
            ({"goal": "x", "max_steps": 101}, "1..100"),
            ({"goal": "x", "dry_run": False}, "dry_run:false"),
            ({"goal": "x", "live": True}, "live execution is disabled"),
            ({"goal": "x", "guide_only": "yes"}, "boolean"),
        ]
        for args, needle in bad_runs:
            is_err, text, _, _ = client.call_tool("agent_run", args)
            self.assertTrue(is_err, (args, text))
            self.assertIn(needle, text, (args, text))

        bad_polls = [
            ({}, "task_id"),
            ({"task_id": "../etc/passwd"}, "invalid task_id"),
            ({"task_id": "abc/defgh"}, "invalid task_id"),
            ({"task_id": "ABCDEFGH"}, "invalid task_id"),
            ({"task_id": "t-unknown-9999"}, "unknown or expired"),
        ]
        for args, needle in bad_polls:
            is_err, text, _, _ = client.call_tool("agent_poll", args)
            self.assertTrue(is_err, (args, text))
            self.assertIn(needle, text, (args, text))

        # Symlinked task state files are refused.
        link_id = "t-symlink-test01"
        target = os.path.join(state_home, "target.json")
        with open(target, "w", encoding="utf-8") as f:
            f.write('{"status":"done"}')
        link = os.path.join(task_root, link_id + ".json")
        os.symlink(target, link)
        is_err, text, _, _ = client.call_tool("agent_poll", {"task_id": link_id})
        self.assertTrue(is_err, text)
        self.assertIn("unknown or expired", text)

    def test_guide_only_task_completes_without_input(self):
        mock = self.add_mock()
        state_home = self.tempdir()
        env = make_env(state_home, port=mock.port)
        client = self.add_client(env)
        is_err, text, _, _ = client.call_tool("agent_run", {
            "goal": "show where to click",
            "guide_only": True,
            "max_steps": 1,
        })
        self.assertFalse(is_err, text)
        started = json.loads(text)
        self.assertIs(started["guide_only"], True)
        final = self.poll_until_terminal(client, started["task_id"])
        self.assertEqual(final["status"], "done", final)
        self.assertIs(final["guide_only"], True)
        self.assertIn("guide-only", final["log_tail"])
        self.assertNotIn("ran click", final["log_tail"])

    def test_missing_provider_config_fails_cleanly(self):
        state_home = self.tempdir()
        env = make_env(state_home, port=None)
        client = self.add_client(env)
        # Server startup and listing work without any provider key.
        listed = client.request("tools/list")
        self.assertEqual(len(listed["result"]["tools"]), 11)
        is_err, text, _, _ = client.call_tool("agent_run", {"goal": "hello"})
        self.assertFalse(is_err, text)
        started = json.loads(text)
        final = self.poll_until_terminal(client, started["task_id"])
        self.assertEqual(final["status"], "failed", final)
        self.assertEqual(final["exit_code"], 2)
        self.assertIn("config error", final["error"])
        self.assertIn("OPENAI_API_KEY", final["error"])
        self.assertIn("config error", final["log_tail"])
        self.assertNotIn("sk-", json.dumps(final))

    def test_live_task_auto_approval_and_smart_denial(self):
        # Server --allow-live + BLOOD_DRIVE_APPROVAL=auto executes fake desktop input.
        mock = self.add_mock()
        state_home = self.tempdir()
        env = make_env(state_home, port=mock.port, approval="auto")
        client = self.add_client(env, ["--allow-live"])
        is_err, text, _, _ = client.call_tool("agent_run", {
            "goal": "click center",
            "live": True,
            "max_steps": 3,
        })
        self.assertFalse(is_err, text)
        started = json.loads(text)
        self.assertIs(started["dry_run"], False)
        self.assertIn("note", started)
        final = self.poll_until_terminal(client, started["task_id"])
        self.assertEqual(final["status"], "done", final)
        self.assertEqual(final["exit_code"], 0)
        self.assertIs(final["dry_run"], False)
        self.assertEqual(final["approval"], "auto")
        self.assertEqual(final["step"], 2)
        self.assertIn("click(500,500 left)", final["actions"])
        self.assertIn("done", final["actions"][-1])
        self.assertIn("ran click", final["log_tail"])
        self.assertIn("done: clicked the center", final["log_tail"])
        self.assertEqual(final["summary"], "clicked the center")
        self.assertEqual(final["usage"], {"input_tokens": 246, "output_tokens": 90})

        # Smart (default) has no interactive stdin: approval-required click is denied.
        mock2 = self.add_mock()
        state_home2 = self.tempdir()
        env2 = make_env(state_home2, port=mock2.port, approval=None)
        client2 = self.add_client(env2, ["--allow-live"])
        is_err, text, _, _ = client2.call_tool("agent_run", {
            "goal": "click center",
            "live": True,
            "max_steps": 3,
        })
        self.assertFalse(is_err, text)
        started2 = json.loads(text)
        self.assertIs(started2["dry_run"], False)
        final2 = self.poll_until_terminal(client2, started2["task_id"])
        self.assertEqual(final2["status"], "failed", final2)
        self.assertEqual(final2["exit_code"], 1)
        self.assertIn("not approved", final2["error"])
        self.assertNotIn("ran click", final2["log_tail"])

    def test_stale_task_cleanup(self):
        mock = self.add_mock()
        state_home = self.tempdir()
        task_root = os.path.join(state_home, "blood-drive", "tasks")
        os.makedirs(task_root, mode=0o700, exist_ok=True)
        stale_state = os.path.join(task_root, "t-stale-task-0001.json")
        stale_log = os.path.join(task_root, "t-stale-task-0001.log")
        for path in (stale_state, stale_log):
            with open(path, "w", encoding="utf-8") as f:
                f.write("stale")
            os.utime(path, (1, 1))
        env = make_env(state_home, port=mock.port, ttl=1)
        client = self.add_client(env)
        is_err, text, _, _ = client.call_tool("agent_run", {"goal": "click center", "max_steps": 1})
        self.assertFalse(is_err, text)
        self.assertFalse(os.path.exists(stale_state))
        self.assertFalse(os.path.exists(stale_log))


if __name__ == "__main__":
    unittest.main()
