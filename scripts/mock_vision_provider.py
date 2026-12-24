#!/usr/bin/env python3
"""Deterministic local mock vision provider for locate/verify integration tests.

Usage: mock_vision_provider.py PORT [chat|responses|anthropic] [LOG_PATH]
PORT may be 0; the chosen port is printed as:
  mock vision provider listening on 127.0.0.1:<port> mode=<mode>
It validates the auth header and request shape for the selected wire style and
returns strict locate/verify JSON based on the user prompt. No real keys needed.
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 18090
MODE = sys.argv[2] if len(sys.argv) > 2 else "chat"
LOG_PATH = sys.argv[3] if len(sys.argv) > 3 else ""
GOOD_KEY = "test-key"


def log(line):
    if LOG_PATH:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def extract_request(mode, path, body):
    """Return (system, user_text, has_png) or None if shape mismatch."""
    if mode == "chat":
        if not path.endswith("/v1/chat/completions"):
            return None
        msgs = body.get("messages")
        if not isinstance(msgs, list) or len(msgs) < 2:
            return None
        system = ""
        user_text = ""
        has_png = False
        for m in msgs:
            if not isinstance(m, dict):
                continue
            role = m.get("role")
            content = m.get("content")
            if role == "system" and isinstance(content, str):
                system = content
            if role == "user":
                if isinstance(content, str):
                    user_text = content
                elif isinstance(content, list):
                    texts = []
                    for part in content:
                        if not isinstance(part, dict):
                            continue
                        if part.get("type") == "text" and isinstance(part.get("text"), str):
                            texts.append(part["text"])
                        if part.get("type") == "image_url":
                            url = str((part.get("image_url") or {}).get("url", ""))
                            if url.startswith("data:image/png;base64,") and len(url) > 30:
                                has_png = True
                    user_text = "\n".join(texts)
        if not system or not user_text:
            return None
        return system, user_text, has_png
    if mode == "responses":
        if not path.endswith("/v1/responses"):
            return None
        system = body.get("instructions")
        if not isinstance(system, str) or not system:
            return None
        inp = body.get("input")
        if not isinstance(inp, list) or not inp:
            return None
        texts = []
        has_png = False
        for item in inp:
            if not isinstance(item, dict):
                continue
            content = item.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "input_text" and isinstance(part.get("text"), str):
                    texts.append(part["text"])
                if part.get("type") == "input_image":
                    url = str(part.get("image_url", ""))
                    if url.startswith("data:image/png;base64,") and len(url) > 30:
                        has_png = True
        user_text = "\n".join(texts)
        if not user_text:
            return None
        return system, user_text, has_png
    if mode == "anthropic":
        if not path.endswith("/v1/messages"):
            return None
        system = body.get("system")
        if not isinstance(system, str) or not system:
            return None
        msgs = body.get("messages")
        if not isinstance(msgs, list) or not msgs:
            return None
        texts = []
        has_png = False
        for m in msgs:
            content = m.get("content") if isinstance(m, dict) else None
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text" and isinstance(part.get("text"), str):
                    texts.append(part["text"])
                if part.get("type") == "image":
                    src = part.get("source") or {}
                    data = str(src.get("data", ""))
                    if src.get("type") == "base64" and src.get("media_type") == "image/png" and len(data) > 10:
                        has_png = True
        user_text = "\n".join(texts)
        if not user_text:
            return None
        return system, user_text, has_png
    return None


def decide_reply(system, user_text):
    """Return (content_text, truncated_bool)."""
    ctx = {}
    try:
        parsed = json.loads(user_text)
        if isinstance(parsed, dict):
            ctx = parsed
    except Exception:
        pass
    task = ctx.get("task")
    if task == "locate" or "visual locate helper" in system:
        target = str(ctx.get("target", ""))
        low = target.lower()
        if low == "truncated":
            return json.dumps({"found": True, "x": 10, "y": 10, "width": 50, "height": 20, "confidence": 0.4, "description": "partial"}), True
        if low == "badjson":
            return "this is not JSON at all", False
        if low == "badbox":
            return json.dumps({"found": True, "x": 900, "y": 10, "width": 300, "height": 20, "confidence": 0.5, "description": "overflowing box"}), False
        if low == "missing":
            return json.dumps({"found": False, "x": 0, "y": 0, "width": 0, "height": 0, "confidence": 0.1, "description": "target not visible"}), False
        return json.dumps({
            "found": True,
            "x": 100,
            "y": 200,
            "width": 200,
            "height": 100,
            "confidence": 0.91,
            "description": "Located Save button in toolbar",
        }), False
    if task == "decide" or "typed decision helper" in system:
        questions = ctx.get("questions")
        if not isinstance(questions, list):
            return json.dumps({"error": "missing questions"}), False
        text = str(ctx.get("text", "")).lower()
        names = []
        for q in questions:
            if isinstance(q, dict):
                names.append(str(q.get("name", "")).lower())
        all_hints = " ".join(names) + " " + text
        if "badjson" in all_hints:
            return "this is not JSON at all", False
        if "truncated" in all_hints:
            return '{"answers":[{"name":"x"', True
        answers = []
        for q in questions:
            if not isinstance(q, dict):
                continue
            name = str(q.get("name", ""))
            qtype = str(q.get("type", ""))
            low = (name + " " + str(q.get("instructions", ""))).lower()
            if low.strip() == "missing" or ("missing" in low and "answer" in low):
                continue
            confidence = 0.82
            reason = "mock predicate"
            if qtype == "predicate":
                value = True
                if "badtype" in low:
                    value = "yes"
                if "badrange" in low or "badconf" in low:
                    confidence = 1.4
            elif qtype == "choice":
                choices = q.get("choices")
                first = str(choices[0]) if isinstance(choices, list) and choices else "default"
                value = first
                reason = "mock choice"
                if "badchoice" in low:
                    value = "NotInChoices"
            elif qtype == "score":
                value = 0.63
                reason = "mock score"
                if "badrange" in low or "badscore" in low:
                    value = 1.5
                elif "badtype" in low:
                    value = "high"
            elif qtype == "bbox":
                value = {"x": 100, "y": 200, "width": 200, "height": 100}
                reason = "mock bbox"
                if "badbbox" in low or "badbox" in low:
                    value = {"x": 950, "y": 200, "width": 200, "height": 100}
                elif "badtype" in low:
                    value = "box"
            else:
                value = None
            answers.append({"name": name, "type": qtype, "value": value, "confidence": confidence, "reason": reason})
        return json.dumps({"answers": answers}), False
    if task == "verify" or "visual verification helper" in system:
        expected = str(ctx.get("expected", ""))
        low = expected.lower()
        if "truncated" in low:
            return '{"verdict":"verified","explanation":"partial', True
        if "badverdict" in low:
            return json.dumps({"verdict": "maybe", "explanation": "invalid verdict", "confidence": 0.5}), False
        if "badjson" in low:
            return "plain text refusal, no JSON here", False
        if "unclear" in low:
            return json.dumps({"verdict": "uncertain", "explanation": "Evidence is blurred and insufficient.", "confidence": 0.35}), False
        if "missing" in low or "not visible" in low or "absent" in low:
            return json.dumps({"verdict": "failed", "explanation": "Expected element is not visible.", "confidence": 0.9}), False
        return json.dumps({"verdict": "verified", "explanation": "Expected outcome is visibly confirmed.", "confidence": 0.88}), False
    return json.dumps({"error": "unrecognized prompt"}), False


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send_json(self, status, obj):
        data = json.dumps(obj).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        if MODE == "anthropic":
            key = self.headers.get("x-api-key", "")
            version = self.headers.get("anthropic-version", "")
            auth_ok = key == "rate-limit" or (key == GOOD_KEY and bool(version))
        else:
            auth = self.headers.get("Authorization", "")
            key = auth[7:] if auth.startswith("Bearer ") else ""
            auth_ok = key in (GOOD_KEY, "rate-limit")
        if key == "rate-limit":
            self.send_json(429, {"error": {"message": "mock quota exceeded"}})
            return
        if not auth_ok:
            self.send_json(401, {"error": {"message": "mock invalid credential"}})
            return
        try:
            body = json.loads(raw)
        except Exception:
            self.send_json(400, {"error": {"message": "invalid JSON"}})
            return
        parsed = extract_request(MODE, self.path, body)
        if parsed is None:
            self.send_json(400, {"error": {"message": "mock wire-shape check failed"}})
            return
        system, user_text, has_png = parsed
        ctx = {}
        try:
            parsed_ctx = json.loads(user_text)
            if isinstance(parsed_ctx, dict):
                ctx = parsed_ctx
        except Exception:
            pass
        is_decide = ctx.get("task") == "decide" or "typed decision helper" in system
        if is_decide:
            expects_png = isinstance(ctx.get("screenshot"), dict)
            if expects_png != has_png:
                self.send_json(400, {"error": {"message": "mock decide image attach mismatch"}})
                return
        elif not has_png:
            self.send_json(400, {"error": {"message": "mock expected PNG screenshot"}})
            return
        content, truncated = decide_reply(system, user_text)
        log("POST path=%s mode=%s truncated=%s" % (self.path, MODE, truncated))
        if MODE == "chat":
            self.send_json(200, {
                "id": "mock",
                "object": "chat.completion",
                "choices": [{
                    "index": 0,
                    "message": {"role": "assistant", "content": content},
                    "finish_reason": "length" if truncated else "stop",
                }],
                "usage": {"prompt_tokens": 123, "completion_tokens": 34, "total_tokens": 157},
            })
        elif MODE == "responses":
            if truncated:
                self.send_json(200, {
                    "id": "resp_mock",
                    "object": "response",
                    "status": "incomplete",
                    "incomplete_details": {"reason": "max_output_tokens"},
                    "output": [],
                    "usage": {"input_tokens": 111, "output_tokens": 22},
                })
            else:
                self.send_json(200, {
                    "id": "resp_mock",
                    "object": "response",
                    "status": "completed",
                    "output": [{
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": content}],
                    }],
                    "usage": {"input_tokens": 111, "output_tokens": 22},
                })
        else:
            self.send_json(200, {
                "id": "msg_mock",
                "type": "message",
                "role": "assistant",
                "model": "mock",
                "content": [{"type": "text", "text": content}],
                "stop_reason": "max_tokens" if truncated else "end_turn",
                "usage": {"input_tokens": 44, "output_tokens": 11},
            })


def main():
    server = HTTPServer(("127.0.0.1", PORT), Handler)
    port = server.server_address[1]
    print("mock vision provider listening on 127.0.0.1:%d mode=%s" % (port, MODE), flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
