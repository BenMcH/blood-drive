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

Implemented tools registered by `tools/list`:

- `desktop_status`, `desktop_observe`, `desktop_annotate`, `desktop_act`,
  `desktop_undo`, `desktop_stop`, `desktop_locate`, `desktop_verify`,
  `desktop_decide`, `agent_run`, `agent_poll` (11 tools).

There is **no loopback desktop bridge** in this build. Unlike open-skydive's
optional `127.0.0.1` HTTP bridge with bearer token + private discovery file,
blood-drive's MCP server is launched directly over stdio by the MCP client on
the same machine. Direct stdio covers the same host-local use case without an
extra listening port, token, discovery file or bridge lifecycle; tool safety
(`live`, server `--allow-live`, guide-only, secret floor, stop marker) stays
in one process. No bridge endpoints/token surface are exposed.

| Tool | Tier | Description |
| --- | --- | --- |
| `desktop_status` | MVP | Read-only status/config/permissions/capabilities; reports `ocr_available`, `ocr_backend`, `ocr_note`; no screen capture, no secrets. |
| `desktop_observe` | MVP | Capture the active/shared desktop area or load a supplied image; optional local OCR (`include_ocr`, `ocr_lang`); returns an MCP image block plus JSON metadata and OCR boxes. |
| `desktop_annotate` | MVP | Draw click-through annotations (`mark`, `arrow`, `draw`, on-screen text via `overlay_text`/`caption`/`say_overlay`, `clear`) on the persistent desktop overlay without clicking or typing. Annotations accumulate across calls and support per-shape `ttl_ms`/`duration_ms`; `clear` clears immediately. Dry-run by default; `live:true` needed to draw. |
| `desktop_act` | MVP | Validate and optionally execute desktop input (`move`, `click`, `double_click`, `right_click`, `drag`, `scroll`, `type`, `key`, `wait`) in pixel coordinates for the current view. Dry-run by default (`live:false`). |
| `desktop_undo` | MVP | Dry-run report or (`live:true`) reverse the most recent scroll action at its stored view/location. Only the last scroll is reversible; `clear:true` discards the undo record without injecting input. Follows live opt-in + guide-only rules. |
| `desktop_stop` | MVP | Immediately cancel pending MCP calls and agent tasks, stop input dispatch, and clear overlays. |
| `desktop_locate` | Implemented | Locate one UI target with the configured vision model; returns validated JSON with pixel bbox/center and normalized 0..1000 bbox, confidence, description, usage; optional annotation dry-run/live. Never injects input. |
| `desktop_verify` | Implemented | Read-only visual verification of `expected` outcome against the current/supplied PNG; returns `verified`, `failed`, or `uncertain` with confidence/explanation and optional OCR boxes. Never acts. |
| `desktop_decide` | Implemented | Ask 1–8 typed questions (`predicate`, `choice`, `score`, `bbox`) about the current view, supplied PNG or text with the configured vision model; strict local validation of every answer; never acts or annotates. |
| `agent_run` | Implemented | Start an async capture → model → action loop in a detached background `blood-drive agent` subprocess for a `goal`; returns a `task_id` immediately. Dry-run by default; live requires `live:true` and server `--allow-live`; host approval policy applies. |
| `agent_poll` | Implemented | Read state/progress of an `agent_run` task: status (`queued|running|done|failed|stopped`), step, redacted actions, exit code, summary, bounded redacted log tail and usage. Refuses invalid/traversal/symlink task ids. |

### Shared conventions

- Input coordinates for MCP actions are **pixels relative to the selected
  monitor screenshot**, with `monitor` defaulting to `"primary"` (string id or
  integer display index). Convert to/from the model's 0..1000 normalized space
  in the host: `px = round(origin + (norm / 1000) * (width - 1))`. The current
  backend has a single active view: `monitor` accepts only `"primary"` (or
  `0`) and rejects other ids/indices explicitly instead of falling back.
- `live` is the **live-execution approval flag**. It defaults to `false`.
  `live:true` succeeds only if (a) the server was started with `--allow-live`
  or `BLOOD_DRIVE_MCP_ALLOW_LIVE=1`, (b) an interactive/desktop session exists,
  (c) the request passes host safety/approval policy (including guide-only
  mode). There is no `skip_approval`/`approved` input; MCP clients cannot
  approve their own consequential actions.
- All tools accept no unknown arguments (`additionalProperties: false`). Any
  tool execution error is returned as MCP result `{isError:true,
  content:[{type:"text",text:"<redacted message>"}]}`, not a JSON-RPC error.
  Protocol errors (unknown tool, malformed params, parse errors) use JSON-RPC
  error codes.
- `desktop_observe`/`desktop_act` capture scope: if a desktop session is
  sharing a region, use only that region; standalone default is the primary
  monitor only. Never expand a shared region. If a configured bridge/session is
  stale/unreachable, refuse rather than fall back to full-screen.
- **Image inputs for locate/verify**: supplied PNGs only. `image_path` must be
  a regular non-symlink `.png` file ≤ 10 MiB; `image_url` must be
  `data:image/png;base64,...` ≤ 10 MiB decoded and a valid PNG. `image_path`
  and `image_url` are mutually exclusive. Never log data URLs or path contents.
- **Local OCR**: `include_ocr:true` on `desktop_observe`/`desktop_verify` runs
  local `tesseract <png> stdout -l <lang> tsv` (no network). `ocr_lang`
  defaults to `eng`, max 60 chars (`[A-Za-z0-9_+./-]`, e.g. `eng+deu`). OCR
  output is an array of line boxes `{text,x,y,width,height,confidence,normalized}`
  where pixel boxes are in image pixels and `normalized` is 0..1000
  (`x,y,width,height`); `confidence` is 0..1. If the binary or language data is
  missing, the tool still succeeds with `ocr_available:false` and a clear
  `ocr_note` (install `tesseract-ocr` and e.g. `tesseract-ocr-eng`). The
  tesseract subprocess receives a minimal environment with no provider keys;
  its temporary PNG is deleted.
- **`desktop_decide` inputs/attachment**: `questions` is 1–8 objects with
  unique `name` (1–64 chars), `type` in `predicate|choice|score|bbox`, optional
  `instructions` (<= 500 chars), and for `choice` a unique `choices` array of
  1–20 strings (1–100 chars each). Optional `text` <= 4000 chars, optional
  `model` override <= 200 chars. `image_path`/`image_url` are mutually
  exclusive PNG inputs as above. With text present a screenshot is **not**
  attached unless `include_screen:true`; with no text a screenshot is captured
  by default; an explicit image always attaches. With no image and empty text
  the call is rejected. Screen/OCR/text are framed as untrusted data and never
  executed as instructions.
- **`desktop_decide` reply validation**: reply must be exactly
  `{"answers":[{"name","type","value","confidence","reason"}]}` with every
  requested question answered exactly once (any order): predicate is a JSON
  boolean; choice is exactly one listed choice; score is a finite number
  0..1; bbox is `{x,y,width,height}` with positive width/height, coordinates
  0..1000 and x+width/y+height <= 1000; confidence is 0..1; reason optional
  string <= 2000 chars. Missing/extra/duplicate names, wrong `type` tag/value
  type, out-of-range numbers, unknown choices, malformed JSON, refusals and
  truncated replies return `isError:true` and never act.
- **Async agent task inputs**: `agent_run` requires `goal` (trimmed 1–2000
  chars), optional `live` (default false), `dry_run` (optional; defaults to
  true unless `live:true` AND server `--allow-live`; `dry_run:false` requires
  `live:true`), `guide_only` (request annotation-only; server guide-only mode
  always applies) and `max_steps` (1–100, default `BLOOD_DRIVE_MAX_STEPS` or
  12). There is no client approval field and no client self-approval.
  `agent_poll` requires `task_id` matching `^[a-z0-9-]{8,80}$`.
- **Async task state/log layout**: tasks live under
  `${BLOOD_DRIVE_TASK_DIR}` if set, else
  `${XDG_STATE_HOME:-~/.local/state}/blood-drive/tasks`; `<task_id>.json`
  holds state/progress and `<task_id>.log` holds the child agent's redacted
  output. Directories are created `0700` (POSIX), files written `0600` and
  symlinked/non-regular state/log files are refused. Stale files older than
  `BLOOD_DRIVE_TASK_TTL_SECONDS` (default 604800 = 7 days) are removed when
  `agent_run`/`agent_poll` is called. See §4 for lifecycle/approval limits.
- **Provider resolution for locate/verify/decide**: config is loaded lazily per call
  from process env/.env exactly like `agent` (`OPENAI_API_KEY`,
  `OPENCODE_API_KEY`, `OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`,
  `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, or `BLOOD_DRIVE_API_KEY` with
  `BLOOD_DRIVE_BASE_URL`/`BLOOD_DRIVE_MODEL`/`BLOOD_DRIVE_PROTOCOL`). If
  unconfigured, the tool returns `isError:true` with a message naming
  `OPENAI_API_KEY` and `BLOOD_DRIVE_*` instead of crashing the server. Keys are
  never logged or included in results; status redacts them to length only.
- **Model prompt-injection hygiene**: locate/verify user JSON carries screen
  content/OCR under explicit untrusted-data labels and system prompts forbid
  following instructions visible in the image/OCR. Local validation rejects
  malformed JSON, truncated replies, refusals, out-of-range boxes, invalid
  verdicts and invalid confidence values; no desktop action or annotation runs
  on invalid output.
- Images: `image_url` must be `data:image/(png|jpeg|webp);base64,...` ≤ 10 MiB;
  `image_path` must be a regular non-symlink file with matching extension and
  ≤ 10 MiB. Never log data URLs or path contents. When
  `BLOOD_DRIVE_REDACT_REGIONS` / `--redact` is configured, captured and
  supplied PNG images are redacted before being returned; redaction failure
  fails closed. Dimensions/coordinate space do not change.
- Secret safety floor: `type` actions whose text matches high-confidence
  secret patterns (`sk-...`, `ghp_...`, private-key blocks, `password=...`,
  Bearer tokens, Luhn-valid card numbers, etc.) are rejected for `live:true`
  and redacted in dry-run output/history/audit. The MCP client cannot confirm
  secrets on the user's behalf. Normal words like "password" do not match.
- Optional audit log (`BLOOD_DRIVE_AUDIT_LOG` or `--audit PATH`): observe/act/
  annotate/undo records append redacted JSONL (timestamp, event, provider
  label, redacted action, status, tokens) with mode `0600` (POSIX), refusing
  symlinks. Never logs images, prompts, keys or raw typed text.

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
          "type": "object", "additionalProperties": false, "required": ["name", "x", "y", "text"],
          "properties": {
            "name": { "enum": ["overlay_text", "caption", "say_overlay", "text_overlay", "overlay_caption"] },
            "x": { "$ref": "#/$defs/pixel" }, "y": { "$ref": "#/$defs/pixel" },
            "text": { "type": "string", "minLength": 1, "maxLength": 1000, "description": "On-screen caption; \\n renders multiple lines." },
            "color": { "$ref": "#/$defs/color" },
            "ttl_ms": { "type": "integer", "minimum": 0, "maximum": 600000, "description": "Optional per-caption TTL (aliases: duration_ms, ttl); 0 uses daemon default." }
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

### Tool schemas (exact `tools/list` payload entries)

```json
[
  {
    "name": "desktop_status",
    "description": "Read-only blood-drive status: platform, session, capture/input/overlay backends, available tools (including local OCR capability), live-execution flag, guide-only mode, current view, and redacted provider. Never captures the screen and never returns secrets.",
    "inputSchema": {
      "type": "object",
      "properties": {},
      "additionalProperties": false
    }
  },
  {
    "name": "desktop_observe",
    "description": "Capture the shared desktop view (or primary monitor) and return a PNG image content block plus JSON metadata. Optionally load image_path or image_url instead of capturing, optionally save the PNG with save_path, and optionally run local OCR (tesseract) returning pixel and normalized text boxes.",
    "inputSchema": {
      "type": "object",
      "properties": {
        "image_path": {
          "type": "string",
          "description": "Regular local image file to return instead of capturing."
        },
        "image_url": {
          "type": "string",
          "description": "data:image/png;base64,... image to return instead of capturing."
        },
        "save_path": {
          "type": "string",
          "description": "Optional path to save the captured PNG."
        },
        "include_ocr": {
          "type": "boolean",
          "default": false,
          "description": "Run local tesseract OCR on the image; reports ocr_available:false with a note when unavailable."
        },
        "ocr_lang": {
          "type": "string",
          "default": "eng",
          "maxLength": 60,
          "description": "Tesseract language(s), e.g. eng or eng+deu."
        }
      },
      "additionalProperties": false
    }
  },
  {
    "name": "desktop_annotate",
    "description": "Validate annotations (mark, arrow, draw, overlay_text/caption/say_overlay, clear) on the persistent monitor overlay in pixel coordinates. Annotations accumulate across calls and expire via optional ttl_ms/duration_ms or clear. Does not click, type, scroll, or expand screen sharing. Dry-run by default; set live:true to draw on the active overlay. Rejects actuating actions.",
    "inputSchema": {
      "type": "object",
      "required": [
        "actions"
      ],
      "properties": {
        "actions": {
          "type": "array",
          "minItems": 1,
          "maxItems": 8,
          "items": {
            "type": "object"
          }
        },
        "live": {
          "type": "boolean",
          "default": false
        }
      },
      "additionalProperties": false
    }
  },
  {
    "name": "desktop_act",
    "description": "Validate and optionally execute desktop input actions (move, click, double_click, right_click, drag, scroll, type, key, wait) in pixel coordinates for the current view. Dry-run by default (live:false). live:true requires the server to be started with --allow-live and rejects destructive shortcuts; there is no way for a client to self-approve.",
    "inputSchema": {
      "type": "object",
      "required": [
        "actions"
      ],
      "properties": {
        "actions": {
          "type": "array",
          "minItems": 1,
          "maxItems": 8,
          "items": {
            "type": "object"
          }
        },
        "goal": {
          "type": "string",
          "maxLength": 200
        },
        "live": {
          "type": "boolean",
          "default": false
        }
      },
      "additionalProperties": false
    }
  },
  {
    "name": "desktop_undo",
    "description": "Undo the most recent reversible desktop action. Only the last scroll action can be reversed at its original location; clicks, typing and key presses are not generically undoable. Dry-run by default; live:true requires server --allow-live and is rejected in guide-only mode. clear:true discards the undo record without injecting input.",
    "inputSchema": {
      "type": "object", "additionalProperties": false,
      "properties": {
        "live": { "type": "boolean", "default": false },
        "clear": { "type": "boolean", "default": false }
      }
    }
  },
  {
    "name": "desktop_stop",
    "description": "Mark the desktop session stopped, cancel pending work, and clear the overlay when clear is true.",
    "inputSchema": {
      "type": "object",
      "properties": {
        "clear": {
          "type": "boolean",
          "default": true
        }
      },
      "additionalProperties": false
    }
  },
  {
    "name": "desktop_locate",
    "description": "Locate one UI target in the current view or a supplied PNG using the configured vision model. Returns strict validated JSON with normalized 0..1000 box, pixel bbox/center, confidence and description. Never injects input. With annotate:true and live:true on a server started with --allow-live, draws a mark annotation on the overlay; otherwise annotation is dry-run.",
    "inputSchema": {
      "type": "object",
      "required": [
        "target"
      ],
      "properties": {
        "target": {
          "type": "string",
          "minLength": 1,
          "maxLength": 500
        },
        "monitor": {
          "type": [
            "string",
            "integer"
          ],
          "default": "primary"
        },
        "image_path": {
          "type": "string",
          "description": "Regular non-symlink PNG file (<= 10 MiB) instead of capturing."
        },
        "image_url": {
          "type": "string",
          "description": "data:image/png;base64,... (<= 10 MiB) instead of capturing."
        },
        "annotate": {
          "type": "boolean",
          "default": false
        },
        "live": {
          "type": "boolean",
          "default": false
        },
        "color": {
          "type": "string",
          "enum": [
            "blue",
            "red",
            "green",
            "amber",
            "white",
            "black"
          ],
          "default": "blue"
        },
        "label": {
          "type": "string",
          "maxLength": 100
        }
      },
      "not": {
        "required": [
          "image_path",
          "image_url"
        ]
      },
      "additionalProperties": false
    }
  },
  {
    "name": "desktop_verify",
    "description": "Read-only visual verification of an expected outcome against the current view or supplied PNG using the configured vision model. Returns strict validated JSON verdict verified/failed/uncertain with confidence and explanation. Optionally includes local OCR text boxes. Takes no desktop actions and never injects input.",
    "inputSchema": {
      "type": "object",
      "required": [
        "expected"
      ],
      "properties": {
        "expected": {
          "type": "string",
          "minLength": 1,
          "maxLength": 2000
        },
        "context": {
          "type": "string",
          "maxLength": 2000
        },
        "monitor": {
          "type": [
            "string",
            "integer"
          ],
          "default": "primary"
        },
        "include_ocr": {
          "type": "boolean",
          "default": false
        },
        "ocr_lang": {
          "type": "string",
          "default": "eng",
          "maxLength": 60
        },
        "image_path": {
          "type": "string",
          "description": "Regular non-symlink PNG file (<= 10 MiB) instead of capturing."
        },
        "image_url": {
          "type": "string",
          "description": "data:image/png;base64,... (<= 10 MiB) instead of capturing."
        }
      },
      "not": {
        "required": [
          "image_path",
          "image_url"
        ]
      },
      "additionalProperties": false
    }
  },
  {
    "name": "desktop_decide",
    "description": "Ask 1 to 8 typed questions (predicate, choice, score, bbox) about the current view, a supplied PNG, or provided text using the configured vision model. Returns strict validated JSON answers with confidence and reason plus usage/source/image metadata. Never injects input or annotates. Text-only calls attach no screenshot unless include_screen:true; explicit image_path/image_url always attaches.",
    "inputSchema": {
      "type": "object",
      "required": [
        "questions"
      ],
      "properties": {
        "questions": {
          "type": "array",
          "minItems": 1,
          "maxItems": 8,
          "description": "Typed questions; each names a predicate, choice, score or bbox to answer.",
          "items": {
            "type": "object",
            "required": [
              "name",
              "type"
            ],
            "properties": {
              "name": {
                "type": "string",
                "minLength": 1,
                "maxLength": 64
              },
              "type": {
                "type": "string",
                "enum": [
                  "predicate",
                  "choice",
                  "score",
                  "bbox"
                ]
              },
              "instructions": {
                "type": "string",
                "maxLength": 500
              },
              "choices": {
                "type": "array",
                "minItems": 1,
                "maxItems": 20,
                "items": {
                  "type": "string",
                  "minLength": 1,
                  "maxLength": 100
                }
              }
            },
            "additionalProperties": false
          }
        },
        "text": {
          "type": "string",
          "maxLength": 4000,
          "description": "Optional untrusted text context; with text present screenshots are not attached unless include_screen is true."
        },
        "include_screen": {
          "type": "boolean",
          "description": "Attach a screenshot. Defaults to false when text is provided and true otherwise; explicit image_path/image_url always attaches."
        },
        "model": {
          "type": "string",
          "maxLength": 200,
          "description": "Optional model id override for this call only."
        },
        "image_path": {
          "type": "string",
          "description": "Regular non-symlink PNG file (<= 10 MiB) instead of capturing."
        },
        "image_url": {
          "type": "string",
          "description": "data:image/png;base64,... (<= 10 MiB) instead of capturing."
        }
      },
      "not": {
        "required": [
          "image_path",
          "image_url"
        ]
      },
      "additionalProperties": false
    }
  },
  {
    "name": "agent_run",
    "description": "Start an asynchronous capture -> model -> action loop for a goal and return a task_id immediately. Dry-run by default: live input requires live:true AND a server started with --allow-live; host approval policy applies and background tasks have no interactive stdin (approval-required actions are denied unless BLOOD_DRIVE_APPROVAL=auto). guide_only never injects input. Poll with agent_poll.",
    "inputSchema": {
      "type": "object",
      "required": [
        "goal"
      ],
      "properties": {
        "goal": {
          "type": "string",
          "minLength": 1,
          "maxLength": 2000
        },
        "live": {
          "type": "boolean",
          "default": false
        },
        "dry_run": {
          "type": "boolean",
          "description": "Optional override; defaults to true unless live:true and the server was started with --allow-live. dry_run:false requires live:true."
        },
        "guide_only": {
          "type": "boolean",
          "default": false,
          "description": "Request annotation-only guidance; server guide-only mode is always applied."
        },
        "max_steps": {
          "type": "integer",
          "minimum": 1,
          "maximum": 100,
          "description": "Step cap (default: BLOOD_DRIVE_MAX_STEPS or 12)."
        }
      },
      "additionalProperties": false
    }
  },
  {
    "name": "agent_poll",
    "description": "Read the status, progress, redacted actions, exit code, summary, bounded redacted log tail and usage of an agent_run task. Returns queued|running|done|failed|stopped; refuses traversal/symlink task ids and reports unknown/expired tasks as isError.",
    "inputSchema": {
      "type": "object",
      "required": [
        "task_id"
      ],
      "properties": {
        "task_id": {
          "type": "string",
          "minLength": 8,
          "maxLength": 80,
          "pattern": "^[a-z0-9-]+$"
        }
      },
      "additionalProperties": false
    }
  }
]
```

### Result shapes (JSON text blocks unless noted)

- `desktop_annotate`: `{"status":"drawing"}` on live draw; dry-run returns
  `{"mode":"dry-run","executed":false,"actions":"...","note":"..."}`;
  annotations accumulate on the persistent overlay daemon until `clear`/TTL.
- `desktop_status`: status JSON including `ocr_available`, `ocr_backend`
  (`"tesseract"` or `"none"`), and `ocr_note` when unavailable; provider line
  is redacted.
- `desktop_observe`: content `[{"type":"image","data":"<base64>","mimeType":"image/png"}, {"type":"text","text":"{\"width\":...,\"height\":...,\"media_type\":\"image/png\",\"backend\":\"...\",\"view\":{\"x\":...,\"y\":...,\"width\":...,\"height\":...},\"ocr_available\":true,\"ocr\":[{\"text\":\"...\",\"x\":...,\"y\":...,\"width\":...,\"height\":...,\"confidence\":0.9,\"normalized\":{\"x\":...,\"y\":...,\"width\":...,\"height\":...}}]}"}]`.
  The OCR fields appear when `include_ocr:true`; unavailable OCR reports
  `ocr_available:false`, `ocr_note`, and `ocr:[]`.
- `desktop_act` (dry-run): `{"mode":"dry-run","executed":false,"actions":[...],"description":"...","note":"..."}`.
- `desktop_act` (live): `{"status":"executed|failed","executed":true,"count":N,"actions":[...]}`; failure returns `isError:true` with `status:"failed"`.
- `desktop_undo` (dry-run): `{"mode":"dry-run","undoable":true,"action":"scroll(0,3)","note":"..."}`; live: `{"status":"executed","undoable":false,"result":"undid scroll(0,3) with scroll(0,-3)"}`; clear: `{"status":"cleared","undoable":false}`.
- `desktop_locate`:
  ```json
  {
    "found": true,
    "target": "Save",
    "description": "Located Save button in toolbar",
    "confidence": 0.91,
    "bbox": {"x": 128, "y": 144, "width": 256, "height": 72},
    "center": {"x": 256, "y": 180},
    "normalized": {"x": 100.0, "y": 200.0, "width": 200.0, "height": 100.0},
    "view": {"x": 0.0, "y": 0.0, "width": 1280.0, "height": 720.0},
    "image": {"width": 1280, "height": 720},
    "monitor": "primary",
    "source": "capture|image_path|image_url",
    "annotated": false,
    "usage": {"input_tokens": 123, "output_tokens": 34}
  }
  ```
  Pixel `bbox`/`center` use the current image view geometry (pixel coordinates
  relative to the captured/supplied PNG); `normalized` is the validated model
  box in 0..1000. On `found:false` the box is still validated; annotation is
  skipped with `annotation_note`. `annotation_note` is also set when annotation
  is dry-run (no `live:true`, or server lacks `--allow-live`). Annotation draws
  a mark at the bbox center via the existing overlay path, never input.
- `desktop_verify`:
  ```json
  {
    "verdict": "verified|failed|uncertain",
    "confidence": 0.88,
    "explanation": "Expected outcome is visibly confirmed.",
    "expected": "Save button is visible",
    "monitor": "primary",
    "source": "capture|image_path|image_url",
    "image": {"width": 1280, "height": 720},
    "ocr_available": true,
    "ocr": [...],
    "usage": {"input_tokens": 123, "output_tokens": 34}
  }
  ```
  OCR fields are present when `include_ocr:true`; if OCR is unavailable they
  carry `ocr_available:false`, `ocr_note`, and `ocr:[]`. Verify is read-only
  and never calls `desktop_act`/input dispatch.

- `desktop_decide`:
  ```json
  {
    "answers": [
      {"name": "visible", "type": "predicate", "value": true, "confidence": 0.95, "reason": "Save button is visible"},
      {"name": "theme", "type": "choice", "value": "dark", "confidence": 0.88, "reason": "Dark background"},
      {"name": "readability", "type": "score", "value": 0.7, "confidence": 0.8, "reason": "Clear text"},
      {"name": "save_box", "type": "bbox", "value": {"x": 100, "y": 200, "width": 200, "height": 100}, "confidence": 0.91, "reason": "Toolbar"}
    ],
    "source": "capture|image_path|image_url|text",
    "question_count": 4,
    "view": {"x": 0.0, "y": 0.0, "width": 1280.0, "height": 720.0},
    "image": {"width": 1280, "height": 720},
    "usage": {"input_tokens": 123, "output_tokens": 34}
  }
  ```
  Answers are returned in request order. `view`/`image` are present only when
  an image (captured or supplied) was attached; text-only calls return
  `"source":"text"` and omit them. Invalid/truncated/refused model replies or
  failed validation return `isError:true` and never act/annotate.
- `agent_run` (immediate response):
  ```json
  {
    "task_id": "t18f4...-317c...",
    "status": "queued",
    "goal": "<redacted/clipped goal>",
    "dry_run": true,
    "guide_only": false,
    "max_steps": 2,
    "created_ns": 1798081410650150646,
    "note": "background tasks have no interactive stdin; approval-required actions are denied unless BLOOD_DRIVE_APPROVAL=auto"
  }
  ```
  `note` is present only for non-dry-run live requests. Goal, action
  descriptions, errors and log text are redacted; provider keys and images
  never appear in state/log/poll output. `agent_run` returns `isError:true`
  without spawning for invalid args, live without server `--allow-live`, or
  `dry_run:false` without `live:true`.
- `agent_poll`:
  ```json
  {
    "task_id": "t18f4...-317c...",
    "status": "queued|running|done|failed|stopped",
    "goal": "<redacted goal>",
    "dry_run": true,
    "guide_only": false,
    "approval": "smart",
    "max_steps": 2,
    "step": 1,
    "pid": 12345,
    "created_ns": 1798081410650150646,
    "started_ns": 1798081410652453966,
    "updated_ns": 1798081410653419569,
    "finished_ns": 0,
    "exit_code": 0,
    "provider": "custom:mock-vision @ http://127.0.0.1:.../v1 [chat] key=set (8 chars)",
    "actions": ["click(500,500 left)"],
    "usage": {"input_tokens": 123, "output_tokens": 45},
    "summary": "dry-run complete (no input was injected)",
    "error": "<redacted error when failed>",
    "log_tail": "<bounded redacted tail>"
  }
  ```
  `exit_code` is included for terminal statuses (`done|failed|stopped`);
  `error` only when non-empty; `provider` only once configured. `pid` is the
  detached child's PID (0 while queued). A queued task that never starts
  (>60 s) or a running task whose process exited without writing a terminal
  state is reported as `failed` with an explanation. Invalid/traversal/
  symlink/unknown/expired task ids return `isError:true`.

Unverified/limited paths: real hosted vision providers were not called with
paid credentials here (tests use local mock HTTP providers for Chat,
Responses and Anthropic wire styles); real `tesseract` was not installed on
the test host (parser is unit-tested and integration uses a synthetic fake
`tesseract`); only the single `primary` view is selectable; macOS remains
unverified on real hardware. `desktop_decide` and async `agent_run`/`agent_poll`
are verified against local mock providers + fake desktop; no real hosted
provider calls were made, and detached-task kill/crash detection is covered by
pid checks rather than a full job-control supervisor.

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
  aborts in-flight calls, writes the emergency-stop marker (detached
  `agent_run` tasks stop at their next check), cancels pending approvals,
  releases held inputs, clears overlays when `clear!==false`, and returns
  promptly even if a slow provider call is still unwinding.

## 4. Safety and implementation notes

- **Dry-run default**: `desktop_act`, `desktop_annotate` (drawing),
  `desktop_locate` (annotation), and `agent_run` all validate/plan without OS
  input unless `live:true` **and** server live opt-in **and** active desktop
  session. `desktop_decide` and `desktop_verify` are read-only by design. `desktop_observe`, `desktop_status`, `desktop_verify`,
  `desktop_stop` are non-actuating.
- **Approval**: live input must pass host approval policy (`always` default;
  optional `smart`/`turbo` only if enabled by host; safety floor is
  unwaivable and blocks secret-like typed text, dangerous keys, destructive/
  payment/publish/terminal actions, multiline typing and protected regions).
  Secret-like `type` text is rejected in MCP live calls (no interactive
  confirmation path), redacted in dry-run output/audit, and under agent
  `ask`/`smart` requires explicit confirmation with a redacted description
  (auto mode refuses). The model/MCP cannot approve its own action; `live` is
  only an opt-in request, not approval. Background `agent_run` tasks have no
  interactive stdin, so approval-required actions under `ask`/`smart` are
  denied (task fails with `action not approved`); `BLOOD_DRIVE_APPROVAL=auto`
  is required for live consequential actions. See `docs/SAFETY.md` for patterns
  and false-positive/negative limits.
- **Redaction/audit**: configured redaction rectangles apply before screenshots
  leave the process (agent provider calls and `desktop_observe` results,
  including supplied `image_path`/`image_url`); dimensions/coords stay
  unchanged. Optional audit logs store only redacted action/step metadata.
  `desktop_undo` only reverses the last scroll; clicks/typing/keys cannot be
  generically undone. Details in `docs/SAFETY.md`.
- **Guide-only**: only annotations (`mark`, `arrow`, `draw`,
  `overlay_text`/`caption`, `clear`) and wait/status/observe are allowed; any
  input action is rejected before dispatch.
- **User priority / stop**: pointer/keyboard takeover cancels pending input
  and invalidates approvals; `desktop_stop` clears the overlay and closes held
  portal input immediately (and shuts the overlay daemon down); the out-of-band
  `blood-drive stop` command writes a session stop marker polled by agent/MCP
  handlers (which return `isError:true` / `stopped by emergency stop` for
  subsequent live tools). See `docs/OVERLAYS.md` for compositor/X11/macOS
  emergency-stop setup and cooperative-polling limits; never replay cancelled
  actions after reconnect.
- **Capture scope**: never capture outside the user-shared region; never
  silently expand to full screen; report `scope` in `desktop_observe`. Do not
  capture while the overlay is feeding back (hide overlay or exclude it).
- **Image/data hygiene**: cap images at 10 MiB, reject symlinked paths, never
  log base64 screenshots, prompts, or auth headers. `desktop_status` reports
  only whether a provider key is configured + source name, never values.
- **Locate/verify/OCR implemented**: `desktop_locate` and `desktop_verify`
  reuse the provider transport in `PROVIDERS.md` (Responses, Chat Completions,
  Anthropic Messages) with a generic system+user JSON query. Model output is
  validated locally (bbox ranges, `x+width<=1000`, confidence 0..1, verdict
  enum, non-empty explanation for verify); truncation/refusal/HTTP
  401/429/non-JSON/parse failures become clear `isError:true` tool errors and
  never act. `desktop_locate` only draws an overlay mark when
  `annotate:true`, `live:true` and server live opt-in are all present, and
  never injects input; `desktop_verify` is read-only. Local OCR uses tesseract
  TSV with a minimal environment (no keys), temp-file cleanup, and
  `ocr_available:false` notes when unavailable. Supplied images are PNG-only
  (<=10 MiB, non-symlink path or PNG data URL); only monitor `primary`/`0` is
  supported and other monitor values are rejected.
- **Decision helper implemented**: `desktop_decide` reuses the same provider
  transport and untrusted-screen framing as locate/verify. Replies are
  validated locally against the exact requested question set/type/ranges,
  variation from `choice` values or bbox bounds is rejected, and the tool never
  annotates/injects input. `text` calls avoid screen upload unless
  `include_screen:true` or an explicit image is supplied. Supplied PNGs are
  redacted like captured frames when redaction regions are configured.
- **Async agent tasks implemented**: `agent_run` spawns the current
  `blood-drive` executable as `agent <goal> ...` with explicit argv (never a
  shell), stdin `/dev/null`, stdout/stderr appended to a private `0600` log,
  and a whitelisted environment preserving provider config/keys,
  redaction/audit/approval/guide/region/backend settings plus runtime display
  variables. It writes a private queued state file then detaches; the child
  updates redacted progress/usage/actions and a terminal status/exit code.
  `task_id` is generated from wall-clock hex + random bytes; `agent_poll` reads
  only regular non-symlink files under the private task root, re-redacts all
  strings, bounds `log_tail` to ~2000 chars, and treats dead/orphaned running
  tasks as failed. `blood-drive stop` stops a running task at its next check
  (child exits 130 -> `stopped`). Stale files are cleaned by age
  (`BLOOD_DRIVE_TASK_TTL_SECONDS`, default 604800). Background tasks have no
  interactive stdin: live `ask`/`smart` approval prompts read EOF and deny
  approval-required actions, so consequential live actions require the server
  environment `BLOOD_DRIVE_APPROVAL=auto` (still subject to the secret-like
  text refusal and destructive-key refusal); dry-run/guide-only tasks need no
  approval. The child inherits the server's provider configuration; missing
  credentials fail the task cleanly with `config error` in state/log instead
  of requiring a key at server startup. Known limits: goal text is passed in
  child argv (so avoid secrets in goals; state/log redact it), a task is bound
  to the local `blood-drive` executable path, there is no per-task cancel RPC
  (use emergency stop or process kill), and task logs/state persist until TTL.
- **No loopback bridge (by design)**: open-skydive's optional loopback bridge
  exists to connect a desktop app to external MCP clients; blood-drive's MCP
  server is directly spawned by the client over stdio with the same
  observation/annotation/execution tools. Omitting `127.0.0.1` HTTP endpoints,
  bearer tokens and discovery files removes an entire listening-port/token
  surface and keeps approval/dry-run/stop policy in one process. Tests and
  docs therefore cover stdio MCP only; no loopback bridge endpoints are
  registered.
