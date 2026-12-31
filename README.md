# blood-drive

A Skydive-style desktop agent client written in **Blood 0.0.28**. Bring your own
model tokens (OpenAI, OpenCode, OpenRouter, DeepSeek, Anthropic, Gemini, Ollama,
LM Studio or any OpenAI-compatible endpoint) and let the model see the screen,
click, type, scroll, annotate and finish tasks on your desktop.

Two ways to use the same engine:

- **`blood-drive agent "<goal>"`** — capture → model → action loop with approval,
  guide-only and dry-run modes.
- **`blood-drive mcp`** — a stdio Model Context Protocol server so Claude Code,
  Codex, Cursor, OpenCode or any MCP client can observe and control the desktop.

Linux (Wayland first, X11 supported) is implemented today. The macOS backend
(`screencapture` capture, CoreGraphics event input, AppKit click-through
overlay and a bounded Accessibility tree helper) and the Windows backend
(PowerShell/.NET capture, `SendInput`/`SetCursorPos` input, WPF click-through
overlay and a UIAutomation tree helper) are implemented behind the same
platform layer but unverified on real macOS/Windows hardware.

> Independent project. Inspired by OpenAI's Skydive announcement and by the
> open-source [open-skydive](https://github.com/Valen-Team/open-skydive)
> (Apache-2.0) reference; contains no OpenAI code, binaries, artwork or keys.

## Status

Verified on this repository's Ubuntu 24.04 test host:

| Piece | State |
| --- | --- |
| MCP stdio server (newline JSON + Content-Length) | works; 11 tool schemas + protocol tests |
| OpenAI Responses / Chat Completions / Anthropic wire formats | works; live 401 checks + mock-provider end-to-end loop + locate/verify mock integration |
| `desktop_locate` / `desktop_verify` / `desktop_decide` MCP tools | implemented; strict JSON validation + geometry/typed-answer validation unit-tested; Chat/Responses/Anthropic mock-provider integration green (decide includes text-only/capture/supplied PNG); real paid vision calls not made here |
| Async `agent_run` / `agent_poll` MCP tasks | implemented; detached `blood-drive agent` subprocess with private `0700`/`0600` state+log, redacted progress/usage/actions, TTL cleanup and dry-run/guide-only/live approval-policy tests on fake desktop; loopback bridge intentionally omitted (direct stdio MCP) |
| Local OCR (tesseract TSV) | implemented; parser unit-tested + synthetic fake-tesseract integration; `tesseract` binary not installed on this host so real OCR is unverified |
| Screenshot redaction (solid/blur, env/CLI/MCP) | works; pure-Blood PNG codec + safety tests |
| Secret-like typed-text safety floor | works; agent asks/refuses, MCP live rejects; redacted history/errors |
| Last-scroll undo (CLI + MCP `desktop_undo`) | works with fake driver; scroll only; private state file |
| Privacy-preserving JSONL audit log | works; redacted fields, `0600` on POSIX, symlink refusal |
| OpenCode / OpenCode Go presets | works; live 401 checks (Go adds `x-opencode-session`) |
| BYO-token config (`.env`, env, presets, redaction) | works; 4 config tests |
| Config/secret file permission checks (doctor/startup warnings) | works; symlink refusal + mode warnings |
| Linux capture via `grim` (wlroots/Sway/Hyprland) | verified in headless Sway |
| Linux capture via ImageMagick `import` (X11) | implemented |
| Linux capture via portal Screenshot helper | implemented; exercised against the fake portal harness (this container's xdp-wlr frontend did not expose Screenshot) |
| Linux input via native `/dev/uinput` | events verified at kernel level; needs root on this host (`/dev/uinput` is root-only) or `scripts/install-uinput-udev.sh` |
| Linux input via `xdotool` (X11/XWayland) | implemented |
| Linux input via `wtype` (wlroots typing/keys only) | implemented |
| Linux input via `ydotool` 0.1.8 | implemented (needs `ydotoold`) |
| Linux input via xdg-desktop-portal **RemoteDesktop** helper | implemented; verified against a fake D-Bus portal + persistent CLI session; live GNOME/KDE still unverified |
| Linux portal **ScreenCast + PipeWire** live frames | implemented (`portal-stream`); GStreamer elements detected + frame path unit-tested; real PipeWire stream not verified end-to-end here |
| Persistent click-through overlay daemon (Wayland layer-shell) | verified in headless Sway: accumulate/clear/TTL/text, socket `0600`, env hygiene |
| Persistent click-through overlay daemon (native X11 override-redirect + XShape) | verified under Xvfb (no compositor, shaped fallback): mark/arrow/draw/text, accumulate/TTL/clear/stop/idle/one-shot, empty `ShapeInput` click-through, socket `0600`, env hygiene; forced ARGB visual renders; real compositor alpha unverified |
| On-screen text annotations (`overlay_text`/`caption`) | verified (Blood tests + headless Sway and Xvfb pixel diff/TTL) |
| Emergency stop (`blood-drive stop` + compositor hooks) | verified agent/MCP polling + headless Sway clear; X11 double-Esc helper verified under Xvfb; Wayland uses compositor binds |
| GNOME native Wayland overlay | not supported (GNOME lacks layer-shell); use frame annotation/guide-only |
| macOS capture via `screencapture` CLI | implemented; pure command tests on Linux; not run on macOS hardware |
| macOS input via native CoreGraphics helper | implemented (permission error reporting); pure mapping tests on Linux; not run on macOS hardware |
| macOS persistent click-through overlay daemon via AppKit helper (text/TTL/socket) | implemented; pure protocol/spawn tests on Linux; not run on macOS hardware |
| macOS emergency-stop helper (CGEventTap double-Esc) | implemented; not compiled/run on macOS hardware (needs Accessibility) |
| macOS Accessibility tree dump (`ax` helper) | implemented (best effort); not run on macOS hardware |
| macOS ScreenCaptureKit / AX streaming, multi-display union | planned |
| Windows capture via PowerShell + System.Windows.Forms/System.Drawing helper | implemented; pure command tests on Linux; not run on Windows hardware |
| Windows input via PowerShell + `SendInput`/`SetCursorPos` helper | implemented (UIPI/integrity error hints); pure mapping tests on Linux; not run on Windows hardware |
| Windows click-through overlay via WPF helper (PID-file clear) | implemented; pure command/spawn tests on Linux; not run on Windows hardware |
| Windows Accessibility tree dump (`ax` helper, UIAutomation) | implemented (best effort); not run on Windows hardware |
| Windows Graphics Capture / multi-display DPI verification | planned / unverified |
| OpenAI Realtime live mode (`live`) | text-first implemented + mock WS end-to-end verified; adaptive tagged screen frames, frameId stale-rejection, tool approval/execution; official endpoint and real audio hardware untested |
| Realtime audio / voice bridge | best-effort opt-in `helpers/live_audio.py` (PCM16 24 kHz probe/chunk/playback); no audio device here |
| Continuous video stream / Gemini Live | planned (adaptive screenshot stream implemented; WebRTC/Gemini adapter future) |

Read the research and design notes in [`docs/`](docs/):

- [`docs/SKYDIVE_RE.md`](docs/SKYDIVE_RE.md) — what OpenAI Skydive is, what is
  publicly observable, how open-skydive maps to it, and what blood-drive adopts.
- [`docs/LIVE.md`](docs/LIVE.md) — `blood-drive live`: OpenAI Realtime WebSocket session, adaptive tagged frames, frameId protocol, approval/dry-run/guide semantics, audio bridge, security and mock test instructions.
- [`docs/PROVIDERS.md`](docs/PROVIDERS.md) — verified provider endpoints, wire
  formats, env precedence, secret rules, action JSON protocol.
- [`docs/LINUX_WAYLAND.md`](docs/LINUX_WAYLAND.md) — portal, PipeWire, uinput,
  wlroots, layer-shell and headless test details.
- [`docs/PORTAL_BRIDGE.md`](docs/PORTAL_BRIDGE.md) — portal helper protocol,
  permission flow, session lifetime, dependencies and verification notes.
- [`docs/MACOS.md`](docs/MACOS.md) — macOS permissions, native helper build,
  capture/input/overlay/AX mapping, supported features and honest verification
  status (unverified on macOS hardware).
- [`docs/WINDOWS.md`](docs/WINDOWS.md) — Windows PowerShell/.NET helpers,
  integrity-level/UIPI and DPI notes, capture/input/overlay/AX mapping,
  environment overrides and honest verification status (unverified on Windows
  hardware).
- [`docs/OVERLAYS.md`](docs/OVERLAYS.md) — persistent overlay daemon protocol
  (Wayland layer-shell + native X11 override-redirect/XShape), TTLs, on-screen
  text, click-through behavior/transparency fallback, GNOME fallback, emergency
  stop per OS/compositor, and env vars.
- [`docs/MCP.md`](docs/MCP.md) — MCP boundary, tool schemas and reference notes.
- [`docs/SAFETY.md`](docs/SAFETY.md) — screenshot redaction, secret-like
  typed-text policy, scroll undo limits, audit log format/privacy and secret
  file permission checks (threat model and limitations).
- [`docs/BLOOD_RECIPES.md`](docs/BLOOD_RECIPES.md) — verified Blood 0.0.28 API
  recipes used by this implementation.

## Build and test

Requires Blood 0.0.28 and Clang 16+ (see Blood's install docs). On CPUs without
AVX2 set `BLOOD_CPU=generic`.

```sh
cd ~/blood/blood-drive
export BLOOD_CPU=generic
blood pkg fetch
blood check --frozen
blood test --frozen
blood lint --frozen
blood build --frozen --release -o blood-drive
./blood-drive doctor
```

Optional overlay daemon helper (Wayland layer-shell; needs `libwayland-dev`,
`wayland-protocols`, `libcairo2-dev`, `clang`):

```sh
sh helpers/build-overlay.sh
```

Optional native X11 overlay daemon helper (override-redirect + XShape + Cairo;
needs `libx11-dev`, `libxext-dev`, `libxrender-dev`, `libcairo2-dev`, `clang`):

```sh
sh helpers/build-x11-overlay.sh
```

Optional X11 double-Esc emergency-stop helper (needs `libx11-dev`/XKBlib):

```sh
sh helpers/build-x11-stop.sh
```

macOS helpers (must be built on macOS with Xcode Command Line Tools, then grant
Screen Recording and Accessibility permissions; see [`docs/MACOS.md`](docs/MACOS.md)):

```sh
sh helpers/macos/build-helper.sh
```

Windows helpers need no build step: they are PowerShell scripts under
`helpers/windows/` invoked with `-NoProfile -NonInteractive -ExecutionPolicy
Bypass -File` (per-process policy override) and compile small C# P/Invoke
snippets with `Add-Type`. They require Windows PowerShell 5.1+ or PowerShell 7
and an interactive desktop session; see [`docs/WINDOWS.md`](docs/WINDOWS.md).

Optional `/dev/uinput` permission rule (lets a local user create the virtual
pointer/keyboard without sudo; review the script first):

```sh
sudo scripts/install-uinput-udev.sh
```

Portal input and live frames use `helpers/portal_bridge.py` (started on demand
by Blood with a minimal environment; one session is shared across CLI
invocations through a `0600` Unix socket in `$XDG_RUNTIME_DIR`). It needs
`python3-gi`, a running portal backend (RemoteDesktop for input; PipeWire +
GStreamer `pipewiresrc`/`pngenc` for live frames) and DBus. See
[`docs/PORTAL_BRIDGE.md`](docs/PORTAL_BRIDGE.md).

Optional local OCR (`desktop_observe`/`desktop_verify` with `include_ocr:true`)
uses the `tesseract` CLI locally and sends no image or provider key over the
network. On Debian/Ubuntu install the binary and language data explicitly:

```sh
sudo apt-get install tesseract-ocr tesseract-ocr-eng
# extra languages, e.g. German/Spanish: tesseract-ocr-deu tesseract-ocr-spa
```

`ocr_lang` defaults to `eng` and accepts combinations such as `eng+deu`; set
`TESSDATA_PREFIX` if your language data lives outside the default prefix.
Missing `tesseract` or language data is reported as `ocr_available:false` with
a clear note instead of failing the observation. The tesseract subprocess gets
a minimal environment with no provider keys, and its temporary PNG is removed
after parsing.

`desktop_locate` and `desktop_verify` use the same BYO-token provider settings
as `agent`/`desktop_status` (`OPENAI_API_KEY`, `OPENCODE_API_KEY`,
`ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, `DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY`,
or `BLOOD_DRIVE_API_KEY` + `BLOOD_DRIVE_BASE_URL` + `BLOOD_DRIVE_MODEL`); config
is resolved lazily per MCP call. If no provider is configured, the tool returns
a clear `isError:true` message asking for `OPENAI_API_KEY` or `BLOOD_DRIVE_*`.
Provider keys are redacted in status and never logged or sent to tesseract.

## Quickstart

```sh
# Read-only environment/config check (never captures the screen, never prints keys)
./blood-drive doctor

# Screenshot (PNG path) — JSON metadata + base64 PNG on stdout
# With BLOOD_DRIVE_REDACT_REGIONS set, observe/provider images are redacted first.
./blood-drive observe --out /tmp/screen.png

# Direct actions (pixel coordinates in the current view)
./blood-drive move 640 360
./blood-drive click 640 360
./blood-drive type "hello"
./blood-drive key "ctrl+l"

# Undo the last scroll (only the most recent scroll is reversible)
./blood-drive undo            # or: ./blood-drive undo --clear

# Click-through annotations accumulate on the persistent overlay daemon
./blood-drive annotate --actions '[{"name":"mark","x":500,"y":500,"label":"target"}]'
./blood-drive annotate --actions '[{"name":"arrow","x":100,"y":100,"x2":500,"y2":500,"color":"red"}]'
./blood-drive annotate --actions '[{"name":"overlay_text","x":80,"y":80,"text":"step 1\nOpen Settings","color":"amber","ttl_ms":4000}]'
./blood-drive annotate --actions '[{"name":"clear"}]'

# Emergency stop: signals running agent/MCP, clears overlay, releases held input
./blood-drive stop

# MCP server (newline-delimited JSON-RPC on stdin/stdout)
./blood-drive mcp
./blood-drive mcp --allow-live   # permits live client-requested input/overlay

# Live OpenAI Realtime session (dry-run by default; see docs/LIVE.md)
OPENAI_API_KEY=sk-... ./blood-drive live --live --approval auto
printf 'open the downloads page\n' | OPENAI_API_KEY=sk-... ./blood-drive live --live
./blood-drive live --audio --live   # best-effort mic/speaker bridge when tools exist
```

On Wayland, capture uses `grim` on wlroots compositors, otherwise the portal
stream helper when GStreamer is present or the portal Screenshot helper; input
prefers `ydotool`/`dotool`, then the portal RemoteDesktop helper, then
`/dev/uinput`, `wtype` or `xdotool`. On X11, capture uses ImageMagick `import`
and input uses `xdotool`. Override the ladder with `BLOOD_DRIVE_CAPTURE`,
`BLOOD_DRIVE_INPUT` or `BLOOD_DRIVE_OVERLAY` (for example `grim`,
`portal-stream`, `portal-screenshot`, `x11-import`, `portal`, `uinput`,
`xdotool`, `wtype`, `ydotool`, `layer-shell`). On macOS, capture uses
`/usr/sbin/screencapture` and input/overlay/AX use the native helpers under
`helpers/macos/` (set `BLOOD_DRIVE_MACOS_HELPER` /
`BLOOD_DRIVE_MACOS_OVERLAY_HELPER` if needed; examples include
`macos-screencapture`, `macos-cgevent`, `macos-overlay`). On Windows, capture
uses `windows-powershell`, input uses `windows-input` and overlay uses
`windows-overlay` (PowerShell helpers under `helpers/windows/`; override
`BLOOD_DRIVE_WINDOWS_POWERSHELL`, `BLOOD_DRIVE_WINDOWS_HELPER`,
`BLOOD_DRIVE_WINDOWS_CAPTURE_HELPER`, `BLOOD_DRIVE_WINDOWS_OVERLAY_HELPER` or
`BLOOD_DRIVE_WINDOWS_AX_HELPER` as needed; see [`docs/WINDOWS.md`](docs/WINDOWS.md)).

## Agent mode (bring your own tokens)

The model receives the newest screenshot plus a compact JSON context (goal,
screen size, mode, recent actions, last result) and returns one JSON plan of
1–8 actions in normalized `0..1000` coordinates. The loop executes approved
actions, settles, captures again, and repeats until the model returns `done`,
asks a question, the step cap is reached, or you deny an approval.

```sh
# OpenAI Responses API (default for openai)
OPENAI_API_KEY=sk-... ./blood-drive agent "Open Settings and turn on dark mode"

# OpenAI Chat Completions-compatible endpoint
OPENAI_API_KEY=... ./blood-drive agent "Open the downloads page" \
  --provider openai-chat --model gpt-6.1-terra

# OpenCode (Console; or --provider opencode-go for the Go subscription)
OPENCODE_API_KEY=... ./blood-drive agent "Summarize this page" \
  --provider opencode --model deepseek-v4.1-flash

# Local vision model (OpenAI-compatible)
./blood-drive agent "What is on screen?" \
  --provider ollama --model qwen3-vl:8b
# LM Studio: --provider lmstudio --model <loaded-vision-model>

# Any compatible endpoint
BLOOD_DRIVE_BASE_URL=http://127.0.0.1:8080/v1 BLOOD_DRIVE_API_KEY=... \
  ./blood-drive agent "..." --provider custom --model my-vision-model --protocol chat
```

Common options: `--dry-run` (plan only), `--guide-only` (annotations only, never
inputs), `--approval ask|smart|auto` (default `smart`: prompts for click, drag,
typing and key presses; `auto` skips prompts except secret-like typed text which
is always refused; destructive shortcuts are always refused), `--max-steps N`
(default 12), `--once`, `--base-url`, `--protocol`, `--redact x,y,w,h`
(repeatable), `--redact-mode solid|blur`, `--audit PATH`.

### Configuration

Precedence: CLI flags > process environment > `.env` (or
`BLOOD_DRIVE_ENV_FILE`) > preset defaults.

| Variable | Purpose |
| --- | --- |
| `BLOOD_DRIVE_PROVIDER` | `openai`, `openai-chat`, `opencode`, `opencode-go`, `openrouter`, `deepseek`, `anthropic`, `gemini`, `ollama`, `lmstudio`, `custom` |
| `BLOOD_DRIVE_MODEL` | exact model id |
| `BLOOD_DRIVE_BASE_URL` | base URL override (cleartext `http://` allowed only for loopback) |
| `BLOOD_DRIVE_API_KEY` | generic key (takes priority over provider fallback) |
| `BLOOD_DRIVE_PROTOCOL` | `responses`, `chat` or `anthropic` |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL`, `OPENAI_MODEL` | `openai` preset |
| `OPENCODE_API_KEY`, `OPENCODE_MODEL` | `opencode` / `opencode-go` presets |
| `OPENROUTER_API_KEY`, `DEEPSEEK_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY` | respective presets |
| `OLLAMA_HOST`, `LMSTUDIO_HOST` | local server hosts (default `127.0.0.1:11434` / `:1234`) |
| `BLOOD_DRIVE_APPROVAL` | `ask` / `smart` / `auto` |
| `BLOOD_DRIVE_DRY_RUN`, `BLOOD_DRIVE_GUIDE_ONLY` | `1` to enable |
| `BLOOD_DRIVE_REGION` | `x,y,width,height` capture region in pixels |
| `BLOOD_DRIVE_REDACT_REGIONS` | `x,y,w,h;x,y,w,h` pixel rectangles redacted before upload/output |
| `BLOOD_DRIVE_REDACT_MODE` | `solid` (default, opaque black) or `blur` |
| `BLOOD_DRIVE_AUDIT_LOG` | optional JSONL audit log path (`0600`, redacted fields, no images/prompts/keys) |
| `BLOOD_DRIVE_STATE_DIR` | private state dir for `undo.json` (default `.blood-drive`) |
| `BLOOD_DRIVE_TASK_DIR` | async task state/log dir override (default `${XDG_STATE_HOME:-~/.local/state}/blood-drive/tasks`) |
| `BLOOD_DRIVE_TASK_TTL_SECONDS` | stale task file cleanup age in seconds (default `604800`, 7 days) |
| `BLOOD_DRIVE_CAPTURE`, `BLOOD_DRIVE_INPUT`, `BLOOD_DRIVE_OVERLAY` | backend names |
| `BLOOD_DRIVE_WINDOWS_POWERSHELL`, `BLOOD_DRIVE_WINDOWS_HELPER`, `BLOOD_DRIVE_WINDOWS_CAPTURE_HELPER`, `BLOOD_DRIVE_WINDOWS_OVERLAY_HELPER`, `BLOOD_DRIVE_WINDOWS_AX_HELPER` | Windows PowerShell/helper path overrides |
| `BLOOD_DRIVE_WINDOWS_CAPTURE_PRIMARY` | `1` captures the primary display only on Windows (default full virtual screen) |
| `BLOOD_DRIVE_PLATFORM` | `fake` or `windows` forced platform detection for tests/smoke runs |
| `BLOOD_DRIVE_MCP_ALLOW_LIVE` | `1` to permit MCP `live:true` |
| `BLOOD_DRIVE_OVERLAY_TTL_MS` | default per-shape TTL in ms on the persistent overlay (`0`/unset = persist until clear) |
| `BLOOD_DRIVE_OVERLAY_LINGER_MS` | legacy alias for `BLOOD_DRIVE_OVERLAY_TTL_MS` when that is unset |
| `BLOOD_DRIVE_OVERLAY_HELPER` | Linux overlay helper override (default `helpers/bd-overlay` for Wayland; generic fallback for X11 when the X11-specific override is unset) |
| `BLOOD_DRIVE_X11_OVERLAY_HELPER` | native X11 overlay helper override (default `helpers/bd-x11-overlay`) |
| `BLOOD_DRIVE_X11_OVERLAY_MODE` | X11 overlay transparency mode: `auto` (ARGB with compositor, else shaped fallback), `argb`, `shape` |
| `BLOOD_DRIVE_OVERLAY_SOCKET` | overlay daemon Unix socket override for both backends (default `$XDG_RUNTIME_DIR/blood-drive-overlay.sock` Wayland / `blood-drive-x11-overlay.sock` X11) |
| `BLOOD_DRIVE_OVERLAY_IDLE_SECONDS` | idle timeout for the overlay daemon (default 900, `0` disables) |
| `BLOOD_DRIVE_STOP_FILE` | emergency stop marker (default `$XDG_RUNTIME_DIR/blood-drive-stop`) |
| `OPENAI_REALTIME_MODEL`, `OPENAI_REALTIME_VOICE` | live Realtime model (default `gpt-realtime`) and audio voice (default `alloy`) |
| `BLOOD_DRIVE_LIVE_URL` | live WebSocket endpoint override (loopback `ws://` allowed for mocks; custom `wss://` needs `BLOOD_DRIVE_LIVE_ALLOW_CUSTOM=1`) |
| `BLOOD_DRIVE_LIVE_API_KEY` | key for custom/loopback live endpoints (`OPENAI_API_KEY` is never sent there) |
| `BLOOD_DRIVE_LIVE_ALLOW_CUSTOM` | `1` permits a non-loopback custom `wss://` live URL |
| `BLOOD_DRIVE_LIVE_MAX_FPS`, `BLOOD_DRIVE_LIVE_IDLE_MS` | live capture cadence while changing / while unchanged |
| `BLOOD_DRIVE_LIVE_AUDIO` | `1` enables best-effort audio bridge (same as `--audio`) |
| `BLOOD_DRIVE_FRAME_HELPER`, `BLOOD_DRIVE_AUDIO_HELPER` | override `helpers/live_frame.py` / `helpers/live_audio.py` paths |
| `BLOOD_DRIVE_FAKE_VARY` | test-only: fake desktop alternates frame bytes |

Provider presets and verified endpoints are in [`docs/PROVIDERS.md`](docs/PROVIDERS.md).
Keys are held in process memory only, never written to state files, never
logged, and are redacted to `set (N chars)` in status output.

## MCP server

`blood-drive mcp` speaks JSON-RPC 2.0 over stdio. It accepts newline-delimited
JSON (the MCP 2025-06-18 stdio convention) and Content-Length framed messages.

Tools:

| Tool | Behaviour |
| --- | --- |
| `desktop_status` | read-only platform/backend/provider summary, including `ocr_available`/`ocr_backend`/`ocr_note` |
| `desktop_observe` | capture (or load `image_path` / `image_url`) and return MCP image + metadata; optional `save_path` and local `include_ocr`/`ocr_lang`; configured redaction applied |
| `desktop_annotate` | draw click-through marks/arrows/draws/on-screen `overlay_text`/clear on the persistent overlay in pixel coords; annotations accumulate/TTL; dry-run unless `live:true` |
| `desktop_act` | validate (dry-run) or execute pixel action list (`move`, `click`, `double_click`, `right_click`, `drag`, `scroll`, `type`, `key`, `wait`); `live:true` required for input; secret-like typed text is redacted/rejected |
| `desktop_undo` | dry-run report or (`live:true`) reverse the last scroll at its stored location; `clear:true` discards undo state; only scroll is reversible |
| `desktop_stop` | mark stopped, clear overlay (and shut down the overlay daemon), release held portal input |
| `desktop_locate` | locate a target with the configured vision model; strict validated JSON with normalized 0..1000 box, pixel bbox/center, confidence, description; optional dry-run/live overlay mark; never injects input |
| `desktop_verify` | read-only verification of `expected` against the current/supplied PNG using the configured vision model; returns `verified`/`failed`/`uncertain` + confidence/explanation; optional local OCR; never acts |
| `desktop_decide` | ask 1–8 typed questions (`predicate`, `choice`, `score`, `bbox`) about text, a captured/supplied PNG or both (`include_screen`); returns strict validated answers with confidence/reason/usage; never acts or annotates |
| `agent_run` | start an async capture→model→action loop in a detached background `blood-drive agent`; returns `task_id` immediately; dry-run by default, live needs `live:true` + server `--allow-live`, host approval policy applies |
| `agent_poll` | read task status (`queued|running|done|failed|stopped`), step, redacted actions, exit code, summary, bounded redacted log tail and usage; refuses invalid/traversal/symlink task ids |

Safety model:

- Input and overlay are **dry-run by default**. `live:true` only works if the
  server was started with `--allow-live` (or `BLOOD_DRIVE_MCP_ALLOW_LIVE=1`).
- MCP clients cannot self-approve; destructive shortcuts (`alt+f4`,
  `ctrl+alt+del`, `super+q`, ...) are rejected in live MCP calls.
- `BLOOD_DRIVE_GUIDE_ONLY=1` rejects input in live calls (including undo).
- Secret-like typed text is rejected in live MCP calls (no interactive
  approval path); dry-run output is redacted. Screenshots (captured or supplied)
  are redacted before being returned when redaction regions are configured.
- `desktop_undo` follows the same live opt-in + guide-only rules; only the most
  recent scroll action is reversible (clicks/typing/keys are not).
- `desktop_locate` never injects input; its optional overlay mark is dry-run
  unless `annotate:true`, `live:true` **and** the server was started with
  `--allow-live`. `desktop_verify` is strictly read-only. Malformed, truncated,
  refused or out-of-range model replies return `isError:true` and never act.
- `desktop_locate`/`desktop_verify` accept supplied PNGs only via a regular
  non-symlink `image_path` (<=10 MiB) or `data:image/png;base64,...` `image_url`
  (<=10 MiB); the current backend supports only `monitor:"primary"` (or `0`)
  and rejects other monitor IDs instead of silently falling back.
- Screen/OCR text is framed to the model as untrusted data (never instructions)
  and all reply JSON is validated locally before use. Usage token counts are
  reported when the provider returns them.
- Local OCR writes a temporary PNG, runs `tesseract ... stdout -l <lang> tsv`
  with a minimal environment (no provider keys), removes the PNG, and reports
  `ocr_available:false` plus a note when the binary or language data is missing.
- `desktop_decide` frames screen/text as untrusted data, validates every
  answer locally (all questions once, value type/ranges, listed choice, bbox
  bounds, confidence 0..1) and never injects input or draws. Text-only calls
  omit screen capture unless `include_screen:true`; explicit `image_path`/
  `image_url` always attaches (supplied PNGs are redacted when redaction
  regions are configured).
- `agent_run`/`agent_poll` write task state/log under
  `${BLOOD_DRIVE_TASK_DIR:-${XDG_STATE_HOME:-~/.local/state}/blood-drive/tasks}`
  (dirs `0700`, files `0600`, symlinks refused, stale files cleaned after
  `BLOOD_DRIVE_TASK_TTL_SECONDS`, default 7 days). Goals/actions/errors/logs
  are redacted; keys and images are never written. Background tasks have no
  interactive stdin, so live `ask`/`smart` approval prompts deny
  approval-required actions (task fails cleanly); `BLOOD_DRIVE_APPROVAL=auto`
  is needed for live consequential actions. `blood-drive stop` stops a task at
  its next check; missing provider config fails the task with `config error`
  instead of requiring a key at MCP startup. Goal text is passed in child argv
  (avoid secrets in goals).
- No loopback bridge: direct stdio MCP replaces open-skydive's optional
  `127.0.0.1` + bearer-token bridge, avoiding an extra listening port, token
  and discovery file while keeping approval/dry-run/stop policy in one process.
- Tool errors return `{isError:true, content:[{type:"text", ...}]}`; protocol
  errors use JSON-RPC error codes (`-32700`, `-32600`, `-32601`, `-32602`).

Client config examples:

```sh
# Claude Code
claude mcp add blood-drive -- /home/mchone/blood/blood-drive/blood-drive mcp

# Codex (~/.codex/config.toml)
# [mcp_servers.blood-drive]
# command = "/home/mchone/blood/blood-drive/blood-drive"
# args = ["mcp"]

# Cursor (.cursor/mcp.json)
# { "mcpServers": { "blood-drive": { "command": "/home/mchone/blood/blood-drive/blood-drive", "args": ["mcp"] } } }
```

Add `"--allow-live"` to the args when you want the MCP client to control the
desktop (it will still be subject to guide-only mode and the destructive-shortcut
block). For observation/annotation-only workflows leave it off.

## Architecture

```
main.blood        CLI dispatch, direct commands, doctor/observe/annotate/undo/stop
config.blood      providers, presets, .env parsing, redaction config, URL guard, file perms
types.blood       Action model (including overlay_text), coordinate conversion, secret detection/redaction, JSON
image_util.blood  PNG dimensions, base64/data URLs
redact.blood      pure-Blood PNG decode/encode + solid/blur rectangle redaction
audit.blood       redacted JSONL activity log (0600, symlink refusal)
image_util.blood  PNG dimensions, base64/data URLs
platform.blood    environment probing and backend ladder
driver.blood      capture/redact/execute/annotate state, undo record, status JSON
backend.blood     backend dispatch + fake backend
overlay.blood     persistent overlay daemon client, protocol formatting, minimal env
stop.blood        emergency stop marker/polling + portal close cleanup
linux.blood       Linux capture/input/overlay backends
portal.blood      portal helper client (JSON-lines over Unix socket, minimal env)
linux_uinput.blood native /dev/uinput virtual absolute pointer + keyboard (FFI)
macos.blood       macOS screencapture capture, CGEvent/overlay/AX helper dispatch
windows.blood     Windows PowerShell capture/input/WPF overlay/UIA helper dispatch
provider.blood    OpenAI Responses/Chat/Anthropic HTTP clients + generic JSON queries + prompts + redacted errors
vision.blood      locate/verify strict reply validation, geometry and prompt packaging
ocr.blood         local tesseract invocation, minimal env and TSV line-box parser
overlay.blood     persistent overlay daemon protocol/socket client
stop.blood        emergency stop marker polling and marker write
stream.blood      adaptive frame hash/skip, 8-digit frameTag footer, frameId validation, tagged-y mapping
realtime.blood    OpenAI Realtime session.update/items/tool schema, event parser, tool outcomes
live.blood        `blood-drive live` CLI/session loop, approval queue, audio probe, EOF/signal stop
agent.blood       capture -> model -> approve -> execute loop + audit/secret floor + stop checks + task state updates
tasks.blood       async MCP task ids/paths/private 0700/0600 state+log, spawn/detach, redaction, poll report, TTL cleanup
mcp.blood         MCP schemas, tools and JSON-RPC dispatch (locate/verify/decide/OCR, undo, stop, agent tasks)
transport.blood   stdio line/framing loop
helpers/bd-overlay.c   C Wayland layer-shell + cairo persistent click-through overlay daemon
helpers/bd-x11-overlay.c  C X11 override-redirect + XShape + cairo persistent click-through overlay daemon
helpers/bd-x11-stop.c  C X11 XGrabKey double-Esc emergency-stop helper
helpers/portal_bridge.py  portal Screenshot/RemoteDesktop/PipeWire JSON helper (python3-gi)
helpers/live_frame.py     live frame resize + 8-digit footer tagger (stdlib, optional Pillow)
helpers/live_audio.py     best-effort PCM16 24 kHz mic/speaker bridge helper
helpers/build-overlay.sh  builds helpers/bd-overlay
helpers/build-x11-overlay.sh builds helpers/bd-x11-overlay
helpers/build-x11-stop.sh builds helpers/bd-x11-stop
helpers/macos/bd-macos-input.m    C CoreGraphics input + AX tree helper
helpers/macos/bd-macos-overlay.m  ObjC AppKit persistent click-through overlay daemon
helpers/macos/bd-macos-stop.m     ObjC CGEventTap double-Esc emergency-stop helper
helpers/macos/build-helper.sh     builds macOS helpers on macOS
helpers/windows/bd-windows-capture.ps1  PowerShell WinForms/System.Drawing screen capture
helpers/windows/bd-windows-input.ps1    PowerShell Add-Type SendInput/SetCursorPos input
helpers/windows/bd-windows-overlay.ps1  PowerShell WPF click-through overlay (PID-file clear)
helpers/windows/bd-windows-ax.ps1       PowerShell UIAutomation tree dump
scripts/          probes, mock provider(s), mock Realtime WS server, portal/agent/wayland/x11-overlay/live/stop e2e scripts, udev helper
tests/            fake D-Bus portal, Python helper and MCP locate/verify/decide/OCR + async task integration tests
safety_tests.blood unit tests for redaction, secret policy, undo, audit and perms
```

Model-facing actions use normalized coordinates (`0..1000`); MCP and CLI
actions use pixels relative to the current captured view and are converted at
the boundary. With `BLOOD_DRIVE_REGION=x,y,w,h`, capture (where supported) and
actions are scoped to that region; never expanded.

## Tests and verification

```sh
BLOOD_CPU=generic blood check
BLOOD_CPU=generic blood test        # Blood unit/integration tests
BLOOD_CPU=generic blood lint

# Agent loop against a deterministic mock provider (fake desktop, no input)
sh scripts/e2e_fake_agent.sh

# MCP locate/verify/OCR integration against local mock vision providers
# (Chat, Responses, Anthropic; synthetic tesseract, no network/paid keys)
python3 tests/test_mcp_vision.py

# MCP desktop_decide typed questions across Chat/Responses/Anthropic (mock provider)
python3 tests/test_mcp_decide.py

# MCP async agent_run/agent_poll tasks (fake desktop + mock provider)
python3 tests/test_mcp_agent_tasks.py

# Live/Realtime text mode against a local mock WebSocket server (fake desktop):
# session lifecycle, tool execution, stale frameId rejection, default dry-run, EOF
sh scripts/live-e2e.sh

# Headless Wayland integration: capture + persistent overlay accumulation/text/TTL/clear/stop
sh scripts/wayland-e2e.sh
# Plus kernel-level uinput verification (requires sudo for /dev/uinput)
sh scripts/wayland-e2e.sh --with-input

# Native X11 overlay under Xvfb: click-through ShapeInput, mark/arrow/draw/text,
# TTL/clear/stop/idle/one-shot, socket/env checks, shaped + forced-ARGB rendering
sh scripts/x11-overlay-e2e.sh

# Emergency stop: agent loop interruption, MCP stop gate, X11 double-Esc (Xvfb)
sh scripts/stop-e2e.sh

# Read-only environment/portal probe
sh scripts/wayland-probe.sh

# Portal helper unit tests + fake D-Bus portal + Blood CLI integration
python3 tests/test_portal_bridge.py
dbus-run-session -- python3 tests/test_portal_fake.py
sh scripts/portal-e2e.sh            # needs built ./blood-drive
```

## Roadmap / missing pieces

1. **Live verification and hardening**: validate real GNOME/KDE RemoteDesktop
   dialogs and a real PipeWire stream end-to-end, add emergency-stop gating and
   optional restore-token persistence; validate the macOS helpers on real macOS
   hardware (ScreenCaptureKit capture/streaming, multi-display union and AX
   streaming remain future work); validate the Windows PowerShell helpers on
   real Windows hardware (capture/DPI/multi-monitor, `SendInput`/UIPI,
   WPF overlay click-through, UIAutomation tree).
2. **Windows hardening**: verify the implemented PowerShell/.NET backend on a
   real Windows host, then add Windows Graphics Capture / streaming and
   multi-display DPI-aligned overlay capture.
3. **Live/Realtime hardening**: text-first OpenAI Realtime live mode with
   adaptive tagged frames, `frameId` stale rejection, approval/dry-run/guide
   execution and a mock-verified WebSocket client is implemented (`docs/LIVE.md`).
   Remaining gaps: verify against the official Realtime endpoint with a real
   key, validate real microphone/speaker hardware and a lower-latency audio
   bridge, add Gemini Live/Qwen Live adapters, and move from adaptive screenshots
   to a true streaming video transport where needed.
4. **Verification hardening for new backends/features**: validate the portal,
   locate/verify/OCR, macOS and Windows helpers on real hardware/providers;
   remaining work is hosted vision verification, live GNOME/KDE + real PipeWire
   stream checks, multi-monitor selection/DPI and broader OCR language probes.
5. **Remaining overlay/stop polish**: verify macOS AppKit overlay/stop helpers
   on real macOS hardware, validate X11 ARGB compositor alpha blending on a
   real composited X11 desktop/WM (Xvfb verifies the shaped fallback and forced
   ARGB rendering), add X11 multi-monitor/per-output mapping, optional
   GlobalShortcuts portal support, compositor hotplug and per-output coordinates.
6. **Remaining safety work**: OCR/window-aware automatic redaction (current
   redaction is user-configured rectangles only), token-format heuristics
   beyond the built-in high-confidence patterns, and undo for typing/clicks
   (only last-scroll undo is reliably reversible today). See
   [`docs/SAFETY.md`](docs/SAFETY.md) for the current threat model and limits.
7. **MCP parity follow-ups**: `desktop_decide`, async `agent_run`/`agent_poll`,
   private task state/logs and direct-stdio MCP are implemented (loopback
   bridge intentionally not implemented: no extra port/token surface). Still
   verify hosted vision providers for decide, add real host approval UI or
   policy for non-interactive background tasks, consider per-task cancellation
   RPCs beyond emergency stop/TTL cleanup, and keep task-state format versioned
   if more runner backends are added.

## Security notes

- Only capture what you intend to share: the current screen is sent to your
  configured model provider each planning step (or per `desktop_observe`,
  `desktop_locate` or `desktop_verify` call). Supplied `image_path`/`image_url`
  images are sent to the configured provider only by locate/verify; local OCR
  runs tesseract on this machine with no network request and no provider keys.
  `blood-drive live` continuously uploads changed tagged screenshots (and
  microphone/audio when `--audio` works) to the provider; it defaults to
  dry-run and only executes desktop actions with `--live` under the approval
  policy. See [`docs/LIVE.md`](docs/LIVE.md).
  Configure `BLOOD_DRIVE_REDACT_REGIONS` / `--redact` for sensitive rectangles;
  redaction is applied before provider upload and in observe/MCP images, but
  anything outside the rectangles is still visible to the model.
- Secret-like typed text (API keys, private-key blocks, `password=...`, Bearer
  tokens, Luhn-valid card numbers, etc.) is redacted in history/logs, needs
  explicit approval in agent `ask`/`smart` mode and is refused in `auto`/MCP
  live mode. Normal UI text such as "password field" is not blocked; see
  `docs/SAFETY.md` for false-positive/negative limits.
- `desktop_decide` sends only the requested text/questions and (when attached)
  the screenshot to the configured provider; text-only calls avoid screen
  upload unless `include_screen:true`. Async `agent_run` tasks run the same
  capture/provider loop in a detached child with a whitelisted environment;
  task state/logs are private (`0700`/`0600`), redacted, bounded and never
  include keys or images. Background tasks have no interactive approval
  prompts: use dry-run/guide-only, or set `BLOOD_DRIVE_APPROVAL=auto` only when
  you accept live actions under the remaining safety floor. Goal text appears
  in child argv; avoid secrets in goals.
- Do not put API keys in argv; use env or a private `.env`. Never commit `.env`.
  `doctor`/startup warn on group/world-readable `.env`/config/audit files and
  symlinked secret files; config loading refuses symlinked `.env` files.
- Optional `BLOOD_DRIVE_AUDIT_LOG` records redacted action/step metadata, never
  screenshots, prompts, keys or raw typed text. It is created `0600` (POSIX) and
  refuses symlinks, but is local and not tamper-proof. See `docs/SAFETY.md`.
- `undo` / `desktop_undo` only reverses the most recent scroll action; typing,
  clicks, drags and key presses cannot be generically undone.
- Public providers must use HTTPS; cleartext `http://` base URLs are accepted
  only for loopback hosts.
- `/dev/uinput` access allows injecting arbitrary input into the session; grant
  it only to trusted users. The overlay helper is click-through and advertises
  no keyboard interactivity.
- Emergency stop: `blood-drive stop` writes a session stop marker, clears the
  overlay, and closes held portal input; agent/MCP loops check it before and
  between actions (cooperative, not kernel preemption). On Wayland bind a
  compositor shortcut to `blood-drive stop`; on X11 the optional
  `helpers/bd-x11-stop` grabs Escape globally for double-Esc (opt-in; it
  captures Escape from X11 apps while running); on macOS there is an optional
  CGEventTap helper requiring Accessibility. See `docs/OVERLAYS.md`.
- The overlay daemon runs with a minimal explicit environment (provider keys
  are not passed), its socket is mode `0600` in a `0700` runtime directory, and
  its layer/AppKit surfaces are click-through with no keyboard interactivity.
- The portal helper runs with a minimal explicit environment (provider keys
  are not passed) and its daemon socket is mode `0600`. Portal permissions are
  session-scoped; revoking or closing the portal dialog immediately revokes
  input and releases held buttons/keys.
- Windows helpers run via PowerShell with `-NoProfile -NonInteractive
  -ExecutionPolicy Bypass -File` (never a shell) and an environment overlay
  that keeps only Windows/PowerShell runtime variables and blanks inherited
  `BLOOD_DRIVE_*` and key/token/secret/password/auth/cookie variables; they
  never log env or provider secrets. UIPI blocks synthetic input into elevated
  target windows from a non-elevated helper, so run `blood-drive` at the same
  integrity level as the target application. See
  [`docs/WINDOWS.md`](docs/WINDOWS.md).
