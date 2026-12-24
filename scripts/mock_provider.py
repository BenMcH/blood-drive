#!/usr/bin/env python3
"""Tiny deterministic mock provider for blood-drive end-to-end tests.

Usage: mock_provider.py PORT [chat|responses]
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 18080
MODE = sys.argv[2] if len(sys.argv) > 2 else "chat"
COUNT = 0
LOG = open("/tmp/mock_provider.log", "a")


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, status, obj):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        global COUNT
        COUNT += 1
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        auth = self.headers.get("Authorization", "")
        LOG.write("REQ %d path=%s auth=%s len=%d\n" % (COUNT, self.path, auth, len(raw)))
        LOG.flush()
        try:
            body = json.loads(raw)
        except Exception:
            body = {}
        if MODE == "wait":
            if auth != "Bearer test-key" or not self.path.endswith("/v1/chat/completions"):
                self.send_json(400, {"error": {"message": "mock protocol check failed"}})
                return
            content = json.dumps({"summary": "waiting", "actions": [{"name": "wait", "ms": 3000}]})
            resp = {
                "id": "mock-wait",
                "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
            }
            self.send_json(200, resp)
            return
        ok = auth == "Bearer test-key"
        if MODE == "chat":
            messages = body.get("messages", [])
            user = messages[-1].get("content", []) if messages else []
            has_image = any(
                isinstance(p, dict)
                and p.get("type") == "image_url"
                and str(p.get("image_url", {}).get("url", "")).startswith("data:image/png;base64,")
                for p in user
            ) if isinstance(user, list) else False
            ok = ok and self.path.endswith("/v1/chat/completions") and has_image
            if COUNT == 1:
                content = json.dumps({"summary": "click the center", "actions": [{"name": "click", "x": 500, "y": 500}]})
            else:
                content = json.dumps({"summary": "finished", "actions": [{"name": "done", "text": "clicked the center"}]})
            resp = {
                "id": "mock",
                "object": "chat.completion",
                "choices": [{"index": 0, "message": {"role": "assistant", "content": content}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 123, "completion_tokens": 45, "total_tokens": 168},
            }
        else:
            inp = body.get("input", [])
            has_image = False
            if inp and isinstance(inp[0], dict):
                has_image = any(
                    isinstance(p, dict)
                    and p.get("type") == "input_image"
                    and str(p.get("image_url", "")).startswith("data:image/png;base64,")
                    for p in inp[0].get("content", [])
                )
            ok = ok and self.path.endswith("/v1/responses") and has_image and bool(body.get("instructions"))
            if COUNT == 1:
                content = json.dumps({"summary": "move mouse", "actions": [{"name": "move", "x": 200, "y": 300}]})
            else:
                content = json.dumps({"summary": "finished", "actions": [{"name": "done", "text": "moved"}]})
            resp = {
                "id": "resp_mock",
                "object": "response",
                "status": "completed",
                "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": content}]}],
                "usage": {"input_tokens": 111, "output_tokens": 22},
            }
        if not ok:
            self.send_json(400, {"error": {"message": "mock protocol check failed"}})
            return
        self.send_json(200, resp)


server = HTTPServer(("127.0.0.1", PORT), Handler)
print("mock provider listening on 127.0.0.1:%d mode=%s" % (server.server_address[1], MODE), flush=True)
server.serve_forever()
