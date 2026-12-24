# blood-drive MCP server interface

`blood-drive mcp` exposes the desktop loop over Model Context Protocol (stdio).
It is a **desktop-control boundary**, not a sandbox escape: tools are namespaced
with `desktop_`/`agent_`, live input is dry-run by default, and host approval,
safety floor, user takeover, and guide-only rules always apply.

## 1. Reference review (`/tmp/open-skydive`)

- `docs/mcp.md`: seven tools (`skydive_observe`, `skydive_locate`,
  `skydive_decide`, `skydive_annotate`, `skydive_act`, `skydive_verify`,
  `skydive_stop`), standalone vs desktop-bridge modes, four separate
  capabilities (observation scope, remote verification, annotations, live
  execution), and explicit refusal to fall back from bridge-shared capture to
  standalone full-screen capture.
- `desktop/mcp.mjs` L242–375: strict tool schemas; `observe` accepts supplied
  `image_path`/`image_url` (png/jpeg/webp, data URL max 10 MiB) or captures
  primary display; `act` dry-run default (`live` flag); annotate limited to
  `mark/arrow/draw/clear`; verify `expected`/`context` max 2000 chars; tools
  return MCP content blocks (`image` and/or JSON text).
- `desktop/mcp.mjs` L1000–1194: JSON-RPC 2.0 handler: `initialize` returns
  `protocolVersion` (open-skydive uses `2024-11-05`), `capabilities:{tools:{}}`,
  `serverInfo`; `ping` returns `{}`; `tools/list`; `tools/call`; unknown tool is
  JSON-RPC `-32602`; tool execution failures are `result:{isError:true,
  content:[{type:"text",text}]}`; `notifications/cancelled` aborts a request;
  bad JSON `-32700`; bad ids/params `-32600`/`-32602`; unknown method `-32601`.
- `desktop/mcp.mjs` L1086–1194: stdio uses newline-delimited JSON, tracks
  request aborts, and handles `ping`/cancel/`skydive_stop` immediately rather
  than queueing them behind slow calls.
- `desktop/mcp.mjs` L181–238 and desktop bridge: loopback
  `http://127.0.0.1:<port>` with `Authorization: Bearer <token>`; endpoints
  `GET /v1/status`, `GET /v1/observe`, `POST /v1/annotate`, `POST /v1/act`,
  `POST /v1/stop`. Discovery file `bridge.json` is `{pid,port,token,startedAt}`
  in a private 0700 directory, 0600 file, symlinks rejected; env
  `SKYDIVE_MCP_PORT`/`SKYDIVE_MCP_TOKEN` override discovery; explicit bridge
  mode forbids standalone full-screen fallback.
- Limits worth keeping: 1–8 actions per call; action validation before input;
  live call holds a frame/observation ID so stale targets are rejected; single
  interaction per live proposal; stop cancels pending approvals/requests and
  clears overlay; no secrets in status output.

## 2. blood-drive tool surface

Tiering: `desktop_status`, `desktop_observe`, `desktop_annotate`,
`desktop_act`, `desktop_stop` are the MVP/Phase 1 surface.
`desktop_locate`, `desktop_verify`, `agent_run`, `agent_poll` are Phase 2
(provider-backed locate/verify and async autonomous runs). Names are exact.

| Tool | Tier | Description |
| --- | --- | --- |
| `desktop_status` | MVP | Read-only status/config/permissions/capabilities; no screen capture, no secrets. |
| `desktop_observe` | MVP | Capture the active/shared desktop area or load a supplied png/jpeg/webp image; optional local OCR; returns an MCP image block plus pixel metadata. |
| `desktop_annotate` | MVP | Draw click-through annotations (`mark`, `arrow`, `draw`, `clear`) on the desktop overlay without clicking or typing. Dry-run by default; `live:true` needed to draw. |
| `desktop_act` | MVP | Validate and optionally execute desktop input (`move`, `click`, `double_click`, `right_click`, `drag`, `scroll`, `type`, `key`, `wait`) in pixel coordinates for one monitor. Dry-run by default (`live:false`). |
| `desktop_stop` | MVP | Immediately cancel pending MCP calls and agent tasks, stop input dispatch, and clear overlays. |
| `desktop_locate` | Phase 2 | Locate one UI target with the configured model; returns pixel bbox/center, normalized 0..1000 bbox, confidence; optional live annotation. |
| `desktop_verify` | Phase 2 | Read-only visual verification of `expected` outcome against the current/supplied image; returns `verified`, `failed`, or `uncertain`. |
| `agent_run` | Phase 2 | Start an async capture → model → action loop for a goal; returns a `task_id`. Dry-run default; live requires host live opt-in and approval rules. |
| `agent_poll` | Phase 2 | Poll an `agent_run` task for status, step count, last action, and final result. |

### Shared conventions

- Input coordinates for MCP tools are **pixels relative to the selected
  monitor screenshot**, with `monitor` defaulting to `"primary"` (string id or
  integer display index). Convert to/from the model's 0..1000 normalized space
  in the host: `px = round(origin + (norm / 1000) * (width - 1))`. Never infer
  a different monitor or silently fall back to primary when the requested
  monitor is missing.
- `live` is the **live-execution approval flag**. It defaults to `false`.
  `live:true` succeeds only if (a) the server was started with `--allow-live` or
  `BLOOD_DRIVE_ALLOW_LIVE=1`, (b) an interactive/desktop session exists, (c)
  the request passes host safety/approval policy (including guide-only mode).
  There is no `skip_approval`/`approved` input; MCP clients cannot approve
  their own consequential actions.
- All tools accept no unknown arguments (`additionalProperties: false`). Any
  tool execution error is returned as MCP result `{isError:true,
  content:[{type:"text",text:"<redacted message>"}]}`, not a JSON-RPC error.
- `desktop_observe`/`desktop_act` capture scope: if a desktop session is
  sharing a region, use only that region; standalone default is the primary
  monitor only. Never expand a shared region. If a configured bridge/session is
  stale/unreachable, refuse rather than fall back to full-screen.
- Images: `image_url` must be `data:image/(png|jpeg|webp);base64,...` ≤ 10 MiB;
  `image_path` must be a regular non-symlink file with matching extension and
  ≤ 10 MiB. Never log data URLs or path contents.

### Shared JSON Schema `$defs`

Expand these into each `inputSchema` that references them (or bundle them
before returning `tools/list`); MCP clients should receive self-contained
schemas.

```json
{
  "$defs": {
    "monitor": { "type": ["string", "integer"], "default": "primary", "description": "Monitor id (e.g. \"primary\", \"DP-1\") or index." },
    "pixel": { "type": "integer", "minimum": 0, "maximum": 16384 },
    "button": { "type": "string", "enum": ["left", "right", "middle"], "default": "left" },
    "modifier": { "type": "string", "enum": ["shift", "ctrl", "alt", "meta", "primary"] },
    "modifiers": { "type": "array", "maxItems": 4, "uniqueItems": true, "items": { "$ref": "#/$defs/modifier" } },
    "color": { "type": "string", "enum": ["blue", "red", "green", "amber", "white", "black"], "default": "blue" },
    "key": {
      "type": "string",
      "enum": [
        "enter", "tab", "space", "escape", "backspace", "delete",
        "left", "right", "up", "down", "home", "end", "pageup", "pagedown",
        "shift+enter", "shift+tab",
        "primary+a", "primary+c", "primary+v", "primary+x", "primary+z",
        "primary+shift+z", "primary+f", "primary+s", "primary+k", "primary+l",
        "primary+t", "primary+n", "primary+w", "primary+tab", "primary+shift+tab",
        "alt+tab"
      ]
    },
    "imageInput": {
      "type": "object",
      "additionalProperties": false,
      "properties": {
        "image_path": { "type": "string", "description": "Regular non-symlink local image (.png/.jpg/.jpeg/.webp, <=10 MiB)." },
        "image_url": { "type": "string", "description": "data:image/(png|jpeg|webp);base64,... <=10 MiB." }
      },
      "not": { "required": ["image_path", "image_url"] }
    },
    "pixelAction": {
      "oneOf": [
        {
          "type": "object", "additionalProperties": false, "required": ["name", "x", "y"],
          "properties": {
            "name": { "const": "move" },
            "x": { "$ref": "#/$defs/pixel" }, "y": { "$ref": "#/$defs/pixel" },
            "duration_ms": { "type": "integer", "minimum": 0, "maximum": 2000 }
          }
        },
        {
          "type": "object", "additionalProperties": false, "required": ["name", "x", "y"],
          "properties": {
            "name": { "const": "click" },
            "x": { "$ref": "#/$defs/pixel" }, "y": { "$ref": "#/$defs/pixel" },
            "button": { "$ref": "#/$defs/button" },
            "count": { "type": "integer", "minimum": 1, "maximum": 3 },
            "modifiers": { "$ref": "#/$defs/modifiers" },
            "note": { "type": "string", "maxLength": 160 }
          }
        },
        {
          "type": "object", "additionalProperties": false, "required": ["name", "x", "y"],
          "properties": {
            "name": { "const": "double_click" },
            "x": { "$ref": "#/$defs/pixel" }, "y": { "$ref": "#/$defs/pixel" },
            "button": { "$ref": "#/$defs/button" },
            "modifiers": { "$ref": "#/$defs/modifiers" },
            "note": { "type": "string", "maxLength": 160 }
          }
        },
        {
          "type": "object", "additionalProperties": false, "required": ["name", "x", "y"],
          "properties": {
            "name": { "const": "right_click" },
            "x": { "$ref": "#/$defs/pixel" }, "y": { "$ref": "#/$defs/pixel" },
            "modifiers": { "$ref": "#/$defs/modifiers" },
            "note": { "type": "string", "maxLength": 160 }
          }
        },
        {
          "type": "object", "additionalProperties": false, "required": ["name", "x", "y", "x2", "y2"],
          "properties": {
            "name": { "const": "drag" },
            "x": { "$ref": "#/$defs/pixel" }, "y": { "$ref": "#/$defs/pixel" },
            "x2": { "$ref": "#/$defs/pixel" }, "y2": { "$ref": "#/$defs/pixel" },
            "button": { "$ref": "#/$defs/button" },
            "duration_ms": { "type": "integer", "minimum": 50, "maximum": 3000 },
            "modifiers": { "$ref": "#/$defs/modifiers" },
            "note": { "type": "string", "maxLength": 160 }
          }
        },
        {
          "type": "object", "additionalProperties": false, "required": ["name"],
          "properties": {
            "name": { "const": "scroll" },
            "x": { "$ref": "#/$defs/pixel" }, "y": { "$ref": "#/$defs/pixel" },
            "dx": { "type": "integer", "minimum": -3000, "maximum": 3000 },
            "dy": { "type": "integer", "minimum": -3000, "maximum": 3000 },
            "modifiers": { "$ref": "#/$defs/modifiers" },
            "note": { "type": "string", "maxLength": 160 }
          },
          "anyOf": [
            { "required": ["dx"], "properties": { "dx": { "not": { "const": 0 } } } },
            { "required": ["dy"], "properties": { "dy": { "not": { "const": 0 } } } }
          ]
        },
        {
          "type": "object", "additionalProperties": false, "required": ["name", "text"],
          "properties": {
            "name": { "const": "type" },
            "text": { "type": "string", "minLength": 1, "maxLength": 2000 },
            "replace": { "type": "boolean", "default": false },
            "note": { "type": "string", "maxLength": 160 }
          }
        },
        {
          "type": "object", "additionalProperties": false, "required": ["name", "key"],
          "properties": {
            "name": { "const": "key" },
            "key": { "$ref": "#/$defs/key" },
            "note": { "type": "string", "maxLength": 160 }
          }
        },
        {
          "type": "object", "additionalProperties": false, "required": ["name", "ms"],
          "properties": {
            "name": { "const": "wait" },
            "ms": { "type": "integer", "minimum": 50, "maximum": 3000 }
          }
        }
      ]
    },
    "annotationAction": {
      "oneOf": [
        {
          "type": "object", "additionalProperties": false, "required": ["name", "x", "y"],
          "properties": {
            "name": { "const": "mark" },
            "x": { "$ref": "#/$defs/pixel" }, "y": { "$ref": "#/$defs/pixel" },
            "width": { "type": "integer", "minimum": 4, "maximum": 4096 },
            "height": { "type": "integer", "minimum": 4, "maximum": 4096 },
            "shape": { "type": "string", "enum": ["circle", "box", "label"], "default": "circle" },
            "color": { "$ref": "#/$defs/color" },
            "label": { "type": "string", "maxLength": 100 }
          }
        },
        {
          "type": "object", "additionalProperties": false, "required": ["name", "x", "y", "x2", "y2"],
          "properties": {
            "name": { "const": "arrow" },
            "x": { "$ref": "#/$defs/pixel" }, "y": { "$ref": "#/$defs/pixel" },
            "x2": { "$ref": "#/$defs/pixel" }, "y2": { "$ref": "#/$defs/pixel" },
            "color": { "$ref": "#/$defs/color" },
            "label": { "type": "string", "maxLength": 100 }
          }
        },
        {
          "type": "object", "additionalProperties": false, "required": ["name", "points"],
          "properties": {
            "name": { "const": "draw" },
            "points": {
              "type": "array", "minItems": 2, "maxItems": 100,
              "items": { "type": "array", "minItems": 2, "maxItems": 2, "items": { "$ref": "#/$defs/pixel" } }
            },
            "color": { "$ref": "#/$defs/color" },
            "label": { "type": "string", "maxLength": 100 }
          }
        },
        {
          "type": "object", "additionalProperties": false, "required": ["name"],
          "properties": { "name": { "const": "clear" } }
        }
      ]
    }
  }
}
```

### Tool descriptions and `inputSchema` (expand `$defs` above)

```json
[
  {
    "name": "desktop_status",
    "description": "Return read-only blood-drive desktop status: mode (dry-run/live), live-allowed flag, platform/backend, active monitor(s), share scope, session/approval/guide-only state, capabilities, and model provider summary. Never captures the screen and never returns API keys or tokens.",
    "inputSchema": { "type": "object", "additionalProperties": false, "properties": {} }
  },
  {
    "name": "desktop_observe",
    "description": "Capture the currently shared desktop region (or primary monitor in standalone mode) or load a supplied local/data-URL image. Returns an MCP image block plus a text JSON block with monitor/screenshot pixel dimensions and optional local OCR boxes. Never expands a shared region and never falls back to full screen if a bridge/session is stale.",
    "inputSchema": {
      "type": "object", "additionalProperties": false,
      "properties": {
        "monitor": { "$ref": "#/$defs/monitor" },
        "include_ocr": { "type": "boolean", "default": false },
        "ocr_lang": { "type": "string", "default": "eng", "maxLength": 60 },
        "max_width": { "type": "integer", "minimum": 320, "maximum": 3840 },
        "image_path": { "type": "string" },
        "image_url": { "type": "string" }
      },
      "not": { "required": ["image_path", "image_url"] }
    }
  },
  {
    "name": "desktop_annotate",
    "description": "Validate annotations (mark, arrow, draw, clear) on the monitor overlay in pixel coordinates. Does not click, type, scroll, or expand screen sharing. Dry-run by default; set live:true to draw on the active overlay. Rejects actuating actions.",
    "inputSchema": {
      "type": "object", "additionalProperties": false,
      "required": ["actions"],
      "properties": {
        "monitor": { "$ref": "#/$defs/monitor" },
        "actions": { "type": "array", "minItems": 1, "maxItems": 8, "items": { "$ref": "#/$defs/annotationAction" } },
        "live": { "type": "boolean", "default": false, "description": "Draw on the overlay. Requires server live opt-in and an active desktop session; default validates only." }
      }
    }
  },
  {
    "name": "desktop_act",
    "description": "Validate and optionally execute desktop input in pixel coordinates on one monitor. Dry-run by default (live:false). Live requires live:true, server live opt-in, an active session, host approval policy, and safety-floor checks; guide-only mode rejects all input actions. Live calls may execute only one interaction (one gesture, or one click followed by typing); use separate calls for further steps.",
    "inputSchema": {
      "type": "object", "additionalProperties": false,
      "required": ["actions"],
      "properties": {
        "monitor": { "$ref": "#/$defs/monitor" },
        "actions": { "type": "array", "minItems": 1, "maxItems": 8, "items": { "$ref": "#/$defs/pixelAction" } },
        "goal": { "type": "string", "maxLength": 200, "description": "Short label shown in approval UI." },
        "live": { "type": "boolean", "default": false, "description": "Execute live. Requires server live opt-in + active session + host approval; never bypasses approval." }
      }
    }
  },
  {
    "name": "desktop_stop",
    "description": "Immediately cancel pending MCP requests and agent tasks, stop active input dispatch, cancel pending approvals, and optionally clear overlays. Handled urgently even while another tool call is in flight.",
    "inputSchema": {
      "type": "object", "additionalProperties": false,
      "properties": {
        "clear": { "type": "boolean", "default": true, "description": "Also clear annotations/overlay." }
      }
    }
  },
  {
    "name": "desktop_locate",
    "description": "Phase 2: locate a UI element/icon/button by natural-language target using the configured vision model. Returns pixel bbox/center and normalized 0..1000 bbox with confidence; optional live:true + annotate:true draws a mark without clicking.",
    "inputSchema": {
      "type": "object", "additionalProperties": false,
      "required": ["target"],
      "properties": {
        "target": { "type": "string", "minLength": 1, "maxLength": 500 },
        "monitor": { "$ref": "#/$defs/monitor" },
        "image_path": { "type": "string" },
        "image_url": { "type": "string" },
        "annotate": { "type": "boolean", "default": false },
        "live": { "type": "boolean", "default": false },
        "color": { "$ref": "#/$defs/color" },
        "label": { "type": "string", "maxLength": 100 }
      },
      "not": { "required": ["image_path", "image_url"] }
    }
  },
  {
    "name": "desktop_verify",
    "description": "Phase 2: read-only verification of an expected visible outcome against the current/supplied screenshot. Returns verdict verified/failed/uncertain with explanation and confidence; takes no desktop action.",
    "inputSchema": {
      "type": "object", "additionalProperties": false,
      "required": ["expected"],
      "properties": {
        "expected": { "type": "string", "minLength": 1, "maxLength": 2000 },
        "context": { "type": "string", "maxLength": 2000 },
        "monitor": { "$ref": "#/$defs/monitor" },
        "include_ocr": { "type": "boolean", "default": false },
        "ocr_lang": { "type": "string", "maxLength": 60 },
        "image_path": { "type": "string" },
        "image_url": { "type": "string" }
      },
      "not": { "required": ["image_path", "image_url"] }
    }
  },
  {
    "name": "agent_run",
    "description": "Phase 2: start an asynchronous capture -> model -> action loop for a goal. Returns a task_id for agent_poll. Dry-run default; live:true requires server live opt-in, active session, and host approval policy (server clamps any requested policy to host policy). Stops on desktop_stop, takeover, safety block, or max_steps.",
    "inputSchema": {
      "type": "object", "additionalProperties": false,
      "required": ["goal"],
      "properties": {
        "goal": { "type": "string", "minLength": 1, "maxLength": 2000 },
        "monitor": { "$ref": "#/$defs/monitor" },
        "live": { "type": "boolean", "default": false },
        "max_steps": { "type": "integer", "minimum": 1, "maximum": 60, "default": 20 },
        "approval_policy": { "type": "string", "enum": ["always", "smart", "turbo"] }
      }
    }
  },
  {
    "name": "agent_poll",
    "description": "Phase 2: poll an agent_run task; wait_ms allows a short long-poll. Returns status (queued/running/paused/completed/failed/cancelled), steps, last action, pending approval if any, and final result/error.",
    "inputSchema": {
      "type": "object", "additionalProperties": false,
      "required": ["task_id"],
      "properties": {
        "task_id": { "type": "string", "minLength": 1, "maxLength": 128 },
        "wait_ms": { "type": "integer", "minimum": 0, "maximum": 25000, "default": 0 }
      }
    }
  }
]
```

Result shapes (text JSON blocks unless noted):

- `desktop_observe`: content `[{"type":"image","data":"<base64>","mimeType":"image/png"}, {"type":"text","text":"{\"monitor\":{...},\"image\":{\"width\":...,\"height\":...,\"format\":\"png\"},\"scope\":\"shared-region|primary|supplied-image\",\"ocr\":[...]}"}]`.
- `desktop_act` (dry-run): `{"mode":"dry-run","monitor":"primary","actions":[...],"planned":[{"name":"click","x":...,"y":...}],"requires_approval":true,"note":"Pass live:true with an active session to execute."}`.
- `desktop_act` (live): `{"mode":"live","status":"executed|rejected|cancelled|failed|paused_for_approval","executed":true,"executedActions":[...],"approval":{"required":...,"id":...}}`; approval rejection/stop cancels remaining actions.
- `desktop_locate`: `{"found":true,"target":"...","bbox":{"x":..,"y":..,"width":..,"height":..},"center":{"x":..,"y":..},"normalized":{"x":..,"y":..,"width":..,"height":..},"confidence":0.9,"annotated":false}`.
- `desktop_verify`: `{"verdict":"verified|failed|uncertain","confidence":0.9,"explanation":"...","expected":"..."}`.

## 3. stdio transport and JSON-RPC framing

### Framing

- Support MCP **2025-06-18** stdio framing: one JSON-RPC message per line,
  UTF-8, newline-delimited JSON (no embedded newlines; no arrays/batches).
  Output newline-delimited JSON by default.
- Accept legacy/alternate LSP-style framing on input by auto-detecting the
  first non-whitespace bytes of each message: if they start with
  `Content-Length:` (case-insensitive), read headers until `\r\n\r\n` (or
  `\n\n`), parse the byte length, then read exactly that many UTF-8 bytes;
  otherwise read one line. This provides **Content-Length compatibility**
  without requiring clients to advertise it.
- Output via `--framing=content-length` / `BLOOD_DRIVE_MCP_FRAMING=content-length`
  uses `Content-Length: <byteLength>\r\n\r\n<json>` (no extra newline).
  Never mix framings in one session; ignore blank lines; never write logs,
  progress text, or banners to stdout (stderr only). Close cleanly on EOF.
- Reject batch arrays and malformed JSON with JSON-RPC errors; keep stdout
  strictly machine-readable.

### Lifecycle and methods

`initialize` request:

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "method": "initialize",
  "params": {
    "protocolVersion": "2025-06-18",
    "capabilities": {},
    "clientInfo": { "name": "example-client", "version": "1.0.0" }
  }
}
```

blood-drive response:

```json
{
  "jsonrpc": "2.0",
  "id": 1,
  "result": {
    "protocolVersion": "2025-06-18",
    "capabilities": { "tools": { "listChanged": false } },
    "serverInfo": { "name": "blood-drive", "version": "0.1.0" },
    "instructions": "Desktop control is dry-run by default. Set live:true only when the user has approved live control; guide-only mode rejects input. Call desktop_stop to cancel."
  }
}
```

- Supported protocol versions: `2025-06-18` (preferred) and `2024-11-05`
  (open-skydive compatibility). Echo the client's version when supported;
  otherwise return `2025-06-18`.
- Client then sends `notifications/initialized` (method
  `notifications/initialized`, no `id`; server emits no response).
- `ping` request (`{"jsonrpc":"2.0","id":2,"method":"ping"}`) returns
  `{"jsonrpc":"2.0","id":2,"result":{}}`; process it immediately even while a
  tool call is running.
- `tools/list` returns `{"jsonrpc":"2.0","id":3,"result":{"tools":[...]}}`
  using the schemas above (optional pagination cursor if the list grows).
- `tools/call` request:
  ```json
  {"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"desktop_observe","arguments":{"monitor":"primary"}}}
  ```
  Success returns `result` with `content` array (and optional
  `structuredContent` for machine-readable payload); tool-level failures return
  `result: {"isError": true, "content": [{"type":"text","text":"..."}]}`.
  Unknown tool name or non-object `params`/`arguments` is JSON-RPC `-32602`.
- Notifications: `notifications/cancelled` with
  `{"requestId": <id>, "reason": "..."}` aborts that in-flight request; no
  response. Unknown notifications are ignored; unknown requests return
  `-32601`.
- Errors: `-32700` parse error (id null), `-32600` invalid request,
  `-32601` method not found, `-32602` invalid params/unknown tool, `-32603`
  internal error. Include no secrets or stack traces in error messages.
- Concurrency: queue normal tool calls in order, but handle `ping`,
  `notifications/cancelled`, and `desktop_stop` immediately. `desktop_stop`
  aborts all in-flight calls/tasks, cancels pending approvals, releases held
  inputs, clears overlays when `clear!==false`, and returns promptly even if a
  slow provider call is still unwinding.

## 4. Safety and implementation notes

- **Dry-run default**: `desktop_act`, `desktop_annotate` (drawing),
  `desktop_locate` (annotation), and `agent_run` all validate/plan without OS
  input unless `live:true` **and** server live opt-in **and** active desktop
  session. `desktop_observe`, `desktop_status`, `desktop_verify`,
  `desktop_stop` are non-actuating.
- **Approval**: live input must pass host approval policy (`always` default;
  optional `smart`/`turbo` only if enabled by host; safety floor is
  unwaivable and blocks secrets/password fields, destructive/payment/publish/
  terminal actions, multiline typing, dangerous keys, protected regions,
  stale targets). The model/MCP cannot approve its own action; `live` is only
  an opt-in request, not approval.
- **Guide-only**: only annotations (`mark`, `arrow`, `draw`, `clear`) and
  wait/status/observe are allowed; any input action is rejected before
  dispatch.
- **User priority / stop**: pointer/keyboard takeover cancels pending input
  and invalidates approvals; `desktop_stop` and MCP cancellation are immediate;
  held buttons/keys are released on stop; never replay cancelled actions after
  reconnect.
- **Capture scope**: never capture outside the user-shared region; never
  silently expand to full screen; report `scope` in `desktop_observe`. Do not
  capture while the overlay is feeding back (hide overlay or exclude it).
- **Image/data hygiene**: cap images at 10 MiB, reject symlinked paths, never
  log base64 screenshots, prompts, or auth headers. `desktop_status` reports
  only whether a provider key is configured + source name, never values.
- **Phase 2**: implement `desktop_locate`/`desktop_verify` using the provider
  configured in `PROVIDERS.md` with `image + observation text`, returning
  structured JSON; `agent_run`/`agent_poll` wrap the same capture/action loop
  with `max_steps`, approval checkpoints, and cancellation. Keep the MCP
  surface stable if implementation moves to a loopback desktop bridge: use
  `127.0.0.1` + bearer token + private discovery file, and expose
  `GET /v1/status`, `GET /v1/observe`, `POST /v1/annotate`, `POST /v1/act`,
  `POST /v1/stop` to keep tool semantics identical.
