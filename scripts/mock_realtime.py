#!/usr/bin/env python3
"""Minimal stdlib-only mock OpenAI Realtime WebSocket server for e2e tests.

Usage: mock_realtime.py PORT SCENARIO [LOG]
  SCENARIO: happy | stale | dryrun

Performs the RFC 6455 handshake, accepts session.update + screen frames +
text prompts + response.create, emits a propose_desktop_actions function call
and verifies the client's function_call_output. No external packages needed.
"""
import base64
import hashlib
import json
import re
import socket
import struct
import sys
import threading

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 18090
SCENARIO = sys.argv[2] if len(sys.argv) > 2 else "happy"
LOG_PATH = sys.argv[3] if len(sys.argv) > 3 else "/tmp/mock_realtime.log"
LOG_LOCK = threading.Lock()


def log(msg):
    with LOG_LOCK:
        with open(LOG_PATH, "a") as f:
            f.write(msg + "\n")
            f.flush()
        print(msg, flush=True)


def recv_exact(conn, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise EOFError("socket closed")
        buf.extend(chunk)
    return bytes(buf)


def read_frame(conn):
    h = recv_exact(conn, 2)
    opcode = h[0] & 0x0F
    masked = bool(h[1] & 0x80)
    length = h[1] & 0x7F
    if length == 126:
        length = struct.unpack(">H", recv_exact(conn, 2))[0]
    elif length == 127:
        length = struct.unpack(">Q", recv_exact(conn, 8))[0]
    mask = recv_exact(conn, 4) if masked else None
    payload = recv_exact(conn, length)
    if mask:
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
    return opcode, payload


def send_frame(conn, opcode, payload):
    if isinstance(payload, str):
        payload = payload.encode("utf-8")
    header = bytearray([0x80 | opcode])
    n = len(payload)
    if n < 126:
        header.append(n)
    elif n < 65536:
        header.append(126)
        header.extend(struct.pack(">H", n))
    else:
        header.append(127)
        header.extend(struct.pack(">Q", n))
    conn.sendall(bytes(header) + payload)


def send_json(conn, obj):
    send_frame(conn, 1, json.dumps(obj))


def extract_frame_id(text):
    m = re.search(r"frameId=(\d{8})", text or "")
    if not m:
        m = re.search(r'"frameId"\s*:\s*"(\d{8})"', text or "")
    return m.group(1) if m else ""


def parse_item(item):
    """Return (kind, text, image_url, frame_id) for a conversation.item.create item."""
    itype = item.get("type", "")
    if itype == "function_call_output":
        return ("function_call_output", item.get("output", ""), "", "")
    if itype == "message":
        texts = []
        image = ""
        for part in item.get("content", []):
            if part.get("type") == "input_text":
                texts.append(part.get("text", ""))
            elif part.get("type") == "input_image":
                image = part.get("image_url", "")
        text = "\n".join(texts)
        fid = extract_frame_id(text)
        if "User request:" in text:
            return ("prompt", text, image, fid)
        if "Screen frame frameId=" in text:
            return ("frame", text, image, fid)
        return ("message", text, image, fid)
    return (itype, "", "", "")


def main():
    open(LOG_PATH, "w").close()
    log("START scenario=%s port=%d" % (SCENARIO, PORT))
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", PORT))
    srv.listen(1)
    srv.settimeout(25.0)
    failed = []
    try:
        conn, _addr = srv.accept()
    except socket.timeout:
        log("RESULT FAIL accept timeout")
        return 1
    conn.settimeout(25.0)
    try:
        request = b""
        while b"\r\n\r\n" not in request:
            chunk = conn.recv(4096)
            if not chunk:
                raise EOFError("closed during handshake")
            request += chunk
        head, _rest = request.split(b"\r\n\r\n", 1)
        lines = head.decode("utf-8", "replace").split("\r\n")
        req_line = lines[0]
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        log("HANDSHAKE %s auth=%s" % (req_line, headers.get("authorization", "")))
        if "GET /v1/realtime" not in req_line or "model=" not in req_line:
            failed.append("bad request path")
        if headers.get("authorization") != "Bearer live-test-key":
            failed.append("bad auth header")
        if headers.get("upgrade", "").lower() != "websocket":
            failed.append("missing upgrade")
        key = headers.get("sec-websocket-key", "")
        if not key:
            failed.append("missing ws key")
        accept = base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()
        conn.sendall((
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Accept: %s\r\n\r\n" % accept
        ).encode())

        frame_ids = []
        latest_frame_id = ""
        call_counter = 0
        sent_tool_for_turn = False
        pending_followup = False
        seen_session_update = False
        seen_prompt = False
        tool_args = {}
        scenario_done = False
        closed_clean = False

        def send_tool_call(frame_id):
            nonlocal call_counter, sent_tool_for_turn, tool_args
            call_counter += 1
            call_id = "call_%d" % call_counter
            args = {
                "goal": "click the center",
                "frameId": frame_id,
                "actions": [{"name": "click", "x": 500, "y": 500}],
            }
            tool_args = args
            args_text = json.dumps(args)
            log("SEND_TOOL call_id=%s frameId=%s" % (call_id, frame_id))
            send_json(conn, {"type": "response.created", "response": {"id": "resp_%d" % call_counter}})
            send_json(conn, {
                "type": "response.function_call_arguments.done",
                "call_id": call_id,
                "name": "propose_desktop_actions",
                "arguments": args_text,
            })
            send_json(conn, {
                "type": "response.output_item.done",
                "item": {
                    "type": "function_call",
                    "id": "item_%d" % call_counter,
                    "call_id": call_id,
                    "name": "propose_desktop_actions",
                    "arguments": args_text,
                },
            })
            send_json(conn, {"type": "response.done", "response": {"id": "resp_%d" % call_counter, "status": "completed"}})
            sent_tool_for_turn = True

        def send_final(text):
            nonlocal scenario_done
            send_json(conn, {"type": "response.created", "response": {"id": "resp_final"}})
            send_json(conn, {"type": "response.output_text.delta", "delta": text, "response_id": "resp_final"})
            send_json(conn, {"type": "response.output_text.done", "text": text, "response_id": "resp_final"})
            send_json(conn, {"type": "response.done", "response": {"id": "resp_final", "status": "completed"}})
            scenario_done = True
            log("SENT_FINAL text=%r" % text)

        while True:
            try:
                opcode, payload = read_frame(conn)
            except (EOFError, socket.timeout):
                break
            if opcode == 8:
                closed_clean = True
                try:
                    send_frame(conn, 8, b"")
                except Exception:
                    pass
                break
            if opcode == 9:
                send_frame(conn, 10, payload)
                continue
            if opcode not in (1, 2):
                continue
            try:
                msg = json.loads(payload.decode("utf-8"))
            except Exception:
                log("BAD_JSON")
                failed.append("client sent invalid JSON")
                continue
            mtype = msg.get("type", "")
            if mtype == "session.update":
                session = msg.get("session", {})
                tools = session.get("tools", [])
                tool_names = [t.get("name") for t in tools if isinstance(t, dict)]
                audio_cfg = session.get("audio")
                modalities = session.get("output_modalities")
                params = tools[0].get("parameters", {}) if tools else {}
                ok = ("propose_desktop_actions" in tool_names and
                      params.get("required") == ["goal", "frameId", "actions"] and
                      bool(session.get("instructions")))
                log("SESSION_UPDATE tools=%s modalities=%s audio=%s ok=%s" % (tool_names, modalities, bool(audio_cfg), ok))
                if not ok:
                    failed.append("bad session.update")
                seen_session_update = True
                send_json(conn, {"type": "session.updated", "session": {"id": "sess_mock"}})
            elif mtype == "conversation.item.create":
                kind, text, image, fid = parse_item(msg.get("item", {}))
                if kind == "frame":
                    if fid:
                        if not frame_ids or frame_ids[-1] != fid:
                            frame_ids.append(fid)
                        latest_frame_id = fid
                    img_ok = image.startswith("data:image/png;base64,")
                    try:
                        raw = base64.b64decode(image.split(",", 1)[1]) if img_ok else b""
                        img_ok = img_ok and raw[:8] == b"\x89PNG\r\n\x1a\n"
                    except Exception:
                        img_ok = False
                    log("FRAME frameId=%s image_ok=%s text_len=%d" % (fid, img_ok, len(text)))
                    if not img_ok:
                        failed.append("frame image missing/invalid PNG data URL")
                    if "scaleY=" not in text or "never target the footer" not in text.lower():
                        failed.append("frame context text missing scale/footer note")
                elif kind == "prompt":
                    seen_prompt = True
                    if fid:
                        if not frame_ids or frame_ids[-1] != fid:
                            frame_ids.append(fid)
                        latest_frame_id = fid
                    img_ok = image.startswith("data:image/png;base64,")
                    log("PROMPT frameId=%s image_ok=%s text=%s" % (fid, img_ok, json.dumps(text[:180])))
                    if not img_ok:
                        failed.append("prompt missing tagged image")
                    sent_tool_for_turn = False
                elif kind == "function_call_output":
                    try:
                        out = json.loads(text)
                    except Exception:
                        out = {}
                    log("FUNCTION_OUTPUT output=%s" % json.dumps(out, sort_keys=True))
                    if SCENARIO == "happy":
                        if out.get("status") != "executed" or out.get("executed") is not True or int(out.get("count", 0)) < 1:
                            failed.append("happy: expected executed output")
                    elif SCENARIO == "stale":
                        if out.get("status") != "rejected" or out.get("reason") != "stale_frame" or out.get("executed") is not False:
                            failed.append("stale: expected rejected stale_frame output, got %s/%s" % (out.get("status"), out.get("reason")))
                        else:
                            log("STALE_REJECTED_OK")
                    elif SCENARIO == "dryrun":
                        if out.get("status") != "dry-run" or out.get("executed") is not False:
                            failed.append("dryrun: expected dry-run output")
                        else:
                            log("DRYRUN_OK")
                    pending_followup = True
            elif mtype == "response.create":
                if pending_followup:
                    pending_followup = False
                    send_final("Done.")
                elif seen_prompt and not sent_tool_for_turn:
                    if SCENARIO == "stale":
                        old = ""
                        if len(frame_ids) >= 2:
                            old = frame_ids[0]
                        if not old:
                            old = "00000000"
                        send_tool_call(old)
                    else:
                        send_tool_call(latest_frame_id)
            elif mtype == "response.cancel":
                log("RESPONSE_CANCEL")
            else:
                log("OTHER %s" % mtype)
        if not seen_session_update:
            failed.append("no session.update")
        if not seen_prompt:
            failed.append("no prompt received")
        if not scenario_done:
            failed.append("scenario did not reach final response")
        if not closed_clean:
            failed.append("websocket not closed cleanly")
        if SCENARIO == "happy" and "STALE_REJECTED_OK" in open(LOG_PATH).read():
            failed.append("unexpected stale path")
        log("RESULT %s" % ("OK" if not failed else "FAIL " + "; ".join(failed)))
        return 0 if not failed else 1
    except Exception as exc:
        log("RESULT FAIL exception: %s" % exc)
        return 1
    finally:
        try:
            conn.close()
        except Exception:
            pass
        srv.close()


if __name__ == "__main__":
    sys.exit(main())
