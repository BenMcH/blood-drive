# Live / Realtime mode (`blood-drive live`)

`blood-drive live` is a Skydive/open-skydive-style continuous screen + conversational
session built on the existing capture/input engine and Blood's `http.WsConn`
WebSocket client. It talks to **OpenAI Realtime** (`gpt-realtime` by default) with
your own official `OPENAI_API_KEY`, streams screen frames paced by screen change,
accepts typed prompts from stdin, and handles `propose_desktop_actions` tool
calls through the same validation, approval, dry-run, guide-only and Driver
execution path as `agent`/`mcp`. Audio (mic + speaker) is best-effort optional.

> Independent project; contains no OpenAI code, keys or assets. The protocol
> implementation is based on public OpenAI Realtime events and the
> Apache-2.0 open-skydive reference behavior. The official Realtime endpoint has
> **not** been exercised with a real key in this repository's test host.

## Quick start

```sh
# Dry-run (default): frames + conversation + tool validation, no input/overlay
OPENAI_API_KEY=sk-... ./blood-drive live

# Execute approved-or-auto actions
OPENAI_API_KEY=sk-... ./blood-drive live --live --approval auto

# Guide-only: only mark/arrow/draw/clear annotations may run
OPENAI_API_KEY=sk-... ./blood-drive live --live --guide-only

# Voice (opt-in; prints a privacy warning; falls back to text if audio tools fail)
OPENAI_API_KEY=sk-... ./blood-drive live --live --audio

# Pipe a single prompt; EOF ends the session after the turn completes
printf 'open the downloads page\n' | OPENAI_API_KEY=sk-... ./blood-drive live --live
```

Requirements for tagged frames: `python3` plus `helpers/live_frame.py` (stdlib
only; Pillow is used for speed when installed). Override the helper path with
`BLOOD_DRIVE_FRAME_HELPER`. Frames are captured through the existing
`Driver`/`backend_capture` ladder, so all platform backends work unchanged.

## CLI options

| Option | Meaning |
| --- | --- |
| `--provider openai` | OpenAI Realtime is implemented (`openai` / `openai-realtime` / `realtime`). Other providers are rejected with a clear message; Gemini Live is a future adapter. |
| `--model ID` | Realtime model; default `OPENAI_REALTIME_MODEL` (or legacy `BLOOD_DRIVE_LIVE_MODEL`) else `gpt-realtime`. |
| `--voice NAME` | Output voice for audio mode; default `OPENAI_REALTIME_VOICE` (or `BLOOD_DRIVE_LIVE_VOICE`) else `alloy`. |
| `--base-url URL` | WebSocket endpoint override. Default/only official endpoint is `wss://api.openai.com/v1/realtime`. Custom URLs must pass the checks below. |
| `--live` | Enable real execution through the Driver. Without it live mode is **dry-run**. |
| `--dry-run` | Explicit dry-run (validates/maps proposals, returns `status:"dry-run"`, never injects input/overlay). |
| `--guide-only` | Never inject input; annotation-only plans (`mark`/`arrow`/`draw`/`clear`) may be applied. Input actions are returned as `rejected`/`partial` with `reason:"guide_only"`. |
| `--approval ask\|smart\|auto` | Approval policy for `--live`: `auto` executes immediately; `ask` and `smart` prompt `[y/N]` on stdin for click/drag/type/key actions (move/scroll/wait/annotations need no prompt). Destructive shortcuts are always refused. Default `smart` (or `BLOOD_DRIVE_APPROVAL`). |
| `--audio` | Enable best-effort mic capture + speaker playback (PCM16 mono 24 kHz, server VAD) via `helpers/live_audio.py`. |
| `--input text` | Text prompts from stdin (default). `--input audio` is an alias for `--audio`. |
| `--once` | Exit after the first assistant turn completes. |
| `--duration SECONDS` | Stop after this many seconds (`0` = unlimited). |
| `--max-fps N` | Max capture rate while frames change (1..10, default `1`). Capture pacing is `1000/max-fps` ms while changing. |
| `--idle-ms N` | Capture interval when the screen is unchanged (default `2000` ms). |
| `--max-width N` | Downscale captured frames to this width before tagging (default `BLOOD_DRIVE_MAX_IMAGE_WIDTH` or `1280`). |
| `--no-frame-tag` | Skip the visual footer/resize (debug only; frameId validation still applies). |

Stdin lines are prompts. `/quit` and `/exit` end the session. EOF marks stdin
closed and ends the session once any in-flight prompt/turn/tool completion
finishes. Ctrl+C/SIGTERM interrupts, clears any pending approval, calls
`Driver.stop(clear_overlay=true)` and closes the socket.

## Environment variables

| Variable | Purpose |
| --- | --- |
| `OPENAI_API_KEY` | Official endpoint credential only (`wss://api.openai.com/v1/realtime`). Loaded from env or `.env`/`BLOOD_DRIVE_ENV_FILE`. |
| `OPENAI_REALTIME_MODEL` | Realtime model (default `gpt-realtime`; alias `BLOOD_DRIVE_LIVE_MODEL`). |
| `OPENAI_REALTIME_VOICE` | Audio output voice (default `alloy`; alias `BLOOD_DRIVE_LIVE_VOICE`). |
| `BLOOD_DRIVE_LIVE_URL` / `OPENAI_REALTIME_URL` | Endpoint override (see endpoint rules). |
| `BLOOD_DRIVE_LIVE_API_KEY` | Credential for a custom/loopback endpoint. `OPENAI_API_KEY` is **never** sent to an overridden URL. |
| `BLOOD_DRIVE_LIVE_ALLOW_CUSTOM=1` | Required for a non-loopback custom `wss://` endpoint. Cleartext `ws://` is allowed only for loopback hosts. |
| `BLOOD_DRIVE_LIVE_AUDIO=1` | Same as `--audio`. |
| `BLOOD_DRIVE_LIVE_MAX_FPS`, `BLOOD_DRIVE_LIVE_IDLE_MS` | Capture pacing defaults. |
| `BLOOD_DRIVE_MAX_IMAGE_WIDTH` | Frame downscale width default. |
| `BLOOD_DRIVE_FRAME_HELPER` | Override path to `helpers/live_frame.py`. |
| `BLOOD_DRIVE_AUDIO_HELPER` | Override path to `helpers/live_audio.py`. |
| `BLOOD_DRIVE_CAPTURE`, `BLOOD_DRIVE_INPUT`, `BLOOD_DRIVE_OVERLAY`, `BLOOD_DRIVE_REGION` | Existing platform backend/region overrides. |
| `BLOOD_DRIVE_PLATFORM=fake`, `BLOOD_DRIVE_FAKE_VARY=1` | Test mode: fake desktop and alternating frame bytes (used by `scripts/live-e2e.sh`). |
| `BLOOD_DRIVE_AUDIO_RECORDER`, `BLOOD_DRIVE_AUDIO_PLAYER` | Override audio helper recorder/player commands. |

### Endpoint/credential safety

- Official endpoint (`wss://api.openai.com/v1/realtime`) uses only
  `OPENAI_API_KEY`. Proxy/OpenCode/OpenRouter keys and `BLOOD_DRIVE_API_KEY` are
  never reused.
- A custom endpoint requires `BLOOD_DRIVE_LIVE_API_KEY`; the official
  `OPENAI_API_KEY` is never sent there.
- Cleartext `ws://` is accepted only for loopback hosts (`127.0.0.1`,
  `localhost`, `::1`), for local mocks/tests.
- Custom `wss://` hosts need an explicit `BLOOD_DRIVE_LIVE_ALLOW_CUSTOM=1`.
- Keys are never printed (status shows `key=set (N chars)`), and Authorization
  headers are never logged.

## Frame stream and `frameId` protocol

`stream.blood` implements `FrameStream`:

1. **Adaptive capture**: capture via `Driver.observe()` (`backend_capture`), hash
   the PNG bytes with FNV-1a, and skip unchanged frames (`FrameStream.skipped`).
   Changed frames get a monotonically increasing `revision`; capture cadence is
   `1000/max-fps` ms while changing and `idle_ms` when unchanged.
2. **Tagging**: `helpers/live_frame.py` downscales to `--max-width`, appends a
   black footer with white 5x7-scaled digits showing a random 8-digit frame id
   (10,000,000–99,999,999), and reports geometry (`width`, `height`,
   `content_height`, `footer`, `scale_y`).
3. **Coordinate mapping**: the model sees the *tagged* image (content + footer)
   and uses integer `0..1000` coordinates across the whole tagged image.
   Returned y coordinates are projected back to the screen with
   `scale_y = (height-1)/(content_height-1)`; anything projecting past `1000`
   (footer/outside) is rejected with `reason:"invalid_actions"`. This matches
   open-skydive's `fromLiveFrame` mapping.
4. **Frame-id validation**: the stream remembers the latest and recent frame ids
   (`FrameStream.recent_ids`). Every `propose_desktop_actions` call must echo the
   **current** `frameId`:
   - current → accepted;
   - seen earlier but not current → `status:"rejected", reason:"stale_frame"`;
   - unseen/empty → `status:"rejected", reason:"unknown_frame"`.

The frame is sent as a `conversation.item.create` message with an
`input_text` context (`Screen frame frameId=... revision=... tagged_image=... screen_height=... scaleY=...`)
plus an `input_image` PNG data URL. The footer is also visually readable by the
model. On a typed prompt, the user message contains the prompt text, the frame
context and the latest tagged image, followed by `response.create`.

## Realtime protocol

- WebSocket URL: `wss://api.openai.com/v1/realtime?model=<model>` (Blood
  `http.WsConn.connect`, `Authorization: Bearer <key>`).
- On connect the client sends `session.update`:
  - `session.type = "realtime"`, instructions (desktop agent + footer/coordinate
    rules + never claim success before `function_call_output`),
  - `output_modalities`: `["text"]` in text mode, `["audio"]` with `--audio`,
  - `audio` config only in audio mode: PCM 24 kHz input/output, transcription
    `gpt-4o-mini-transcribe`, `turn_detection: {type:"server_vad",
    create_response:true, interrupt_response:true}`, output voice,
  - tool `propose_desktop_actions` with `goal`, `frameId`, and `actions` schema
    matching the Action JSON (`move/click/double_click/right_click/drag/scroll/
    type/key/wait/mark/arrow/draw/clear/done/ask`, integer coords 0..1000).
- Handled server events: `session.updated`, `response.created`,
  `response.output_audio.delta` / `response.audio.delta`,
  `response.output_audio_transcript.delta` / `.done`,
  `response.output_text.delta` / `.done`,
  `response.function_call_arguments.delta` / `.done`,
  `response.output_item.done` (function_call items),
  `response.done`, `response.cancelled` / `response.canceled`,
  `input_audio_buffer.speech_started` / committed/stopped,
  `conversation.item.input_audio_transcription.completed`, `error`. Unknown
  events are ignored; invalid JSON is ignored.
- Tool-call flow:
  1. dedupe call ids (`seen_calls`), parse `frameId`/`actions`/`goal`,
  2. validate `frameId` (current/stale/unknown) and
     `validate_plan(actions, 8)` (`done` last, `ask` alone, 1..8 actions),
  3. map y coordinates with `scale_y`, reject footer targets,
  4. refuse destructive shortcuts (`alt+f4`, `ctrl+alt+del`, `super+q`, ...),
  5. apply policy: dry-run / guide-only / approval prompt / execute via
     `Driver.apply`/`Driver.annotate`,
  6. reply with `conversation.item.create` containing
     `{type:"function_call_output", call_id, output}` and trigger
     `response.create` for the follow-up turn.
  - Output JSON contains `status` (`executed|rejected|dry-run|partial|failed|pending`),
    `reason`, `executed`, `verified`, `count`, `executedActions`,
    `unexecutedActions`, `frameId`, and `error` when applicable.
  - Approval prompts (`--approval ask|smart`) queue a `PendingApproval`; the next
    stdin line `y`/`yes` executes (after revalidating the frameId is still
    current), anything else rejects with `user_denied`.
  - An action is never reported as succeeded before the host execution returns;
    failures/denials return `executed:false` and `verified:false`.
- Barge-in/interrupt: `response.cancel` is supported by the protocol; Ctrl+C /
  `/quit` stops the session and cancels a pending approval. Audio playback is
  one-shot per delta in this implementation; server VAD `interrupt_response`
  handles model-side barge-in when using a real audio device.

## Audio bridge (best effort)

`--audio` enables `helpers/live_audio.py`:
- `--probe` checks recorder/player tools **and** that the mic yields PCM. If not,
  the client prints `[live] audio disabled: ...; continuing in text mode`,
  sends a text-mode `session.update`, and continues normally.
- Recorder preference: `parecord`, `arecord`, `ffmpeg` (pulse default), or
  `BLOOD_DRIVE_AUDIO_RECORDER`. Player preference: `paplay`, `aplay`, `pw-play`,
  `ffplay`, or `BLOOD_DRIVE_AUDIO_PLAYER`.
- Capture loop records ~100 ms PCM16 chunks at 24 kHz mono (base64) and sends
  `input_audio_buffer.append`. Server audio deltas are passed to the player.
- This is not a low-latency duplex audio engine (each chunk spawns a helper
  process); it is an optional bridge to exercise Realtime audio on a machine
  with working microphone/speaker tooling. Real hardware is **untested** in this
  repository's CI/container.

## Security, privacy, and cost

- **Continuous screen sharing**: while live is running, changed screenshots are
  uploaded to the configured provider (at up to `--max-fps`, or `idle-ms` polls
  locally when unchanged). With `--audio`, microphone PCM and model audio are
  also exchanged. Only run live when you intend to share the current desktop
  and audio with that provider.
- Default is dry-run: the model can propose plans and receive rejections, but no
  input or overlay is applied until `--live` (or `--live --approval auto`).
  Destructive shortcuts are always refused; secrets/payments must be confirmed
  by the user per instructions and approval prompts.
- Screen text is treated as untrusted model input in the instructions; the host
  validates every action and frame binding.
- The provider's own retention/usage terms apply. Realtime audio/screen tokens
  can be expensive: use `--max-fps 1`, a long `idle-ms`, `--duration`, `/quit`
  or Ctrl+C, and monitor your provider dashboard. A 2-second idle poll still
  captures locally but does not upload unchanged frames.
- Custom endpoints require a separate `BLOOD_DRIVE_LIVE_API_KEY`; the official
  key is never forwarded to overrides. Never pass keys in argv; use env or a
  private `.env`.
- Stop/interrupt: Ctrl+C/SIGTERM, `/quit`/`/exit`, stdin EOF (after current turn
  completes), `--duration`, or `--once`. Stop clears the overlay and closes the
  socket; pending approvals are cancelled.

## Mock test instructions

No real key/network is needed:

```sh
BLOOD_CPU=generic blood check
BLOOD_CPU=generic blood test          # includes 10 live/realtime tests
BLOOD_CPU=generic blood lint
BLOOD_CPU=generic blood build --release -o blood-drive
sh scripts/live-e2e.sh                # mock WS server, 3 scenarios
```

`scripts/mock_realtime.py` is a stdlib-only RFC 6455 server that performs the
WebSocket handshake, checks the bearer header, accepts `session.update`
(verifies the tool schema), reads tagged frame/prompt items, sends
`response.function_call_arguments.done` + `response.output_item.done` +
`response.done`, and checks the client's `function_call_output`:
- `happy`: echoed current frameId → client executes click through fake desktop
  → `status:"executed"`, `executed:true`, `count:1`;
- `stale`: uses an older frameId with `BLOOD_DRIVE_FAKE_VARY=1` alternating
  frames → client returns `status:"rejected", reason:"stale_frame"`;
- `dryrun`: default no `--live` → client returns `status:"dry-run"`,
  `executed:false`, `count:0`.
Each case checks EOF shutdown/clean close and overlay stop logs. The mock is
loopback-only and uses `BLOOD_DRIVE_LIVE_API_KEY=live-test-key`.

Manual approval prompt check (same mock, `--approval ask`):

```sh
( sleep 0.3; printf 'click the center\n'; sleep 0.5; printf 'y\n' ) | \
  BLOOD_DRIVE_PLATFORM=fake BLOOD_DRIVE_LIVE_URL=ws://127.0.0.1:18290/v1/realtime \
  BLOOD_DRIVE_LIVE_API_KEY=live-test-key ./blood-drive live --live --approval ask
```

## Verified vs untested

**Verified here (Ubuntu 24.04 container, `BLOOD_CPU=generic`):**
- `blood check`, `blood test` (51 tests, 10 new live/realtime), `blood lint`,
  `blood build --release -o blood-drive`.
- `scripts/live-e2e.sh`: mock WebSocket handshake/auth, `session.update` tool
  schema, tagged frame generation, prompt+image item, tool execution via fake
  desktop, stale frameId rejection, default dry-run, approval prompt manual
  check, EOF shutdown, overlay stop.
- Frame helper (Pillow fast path and stdlib-only fallback via `python3 -S`).
- Audio probe fallback: missing working mic disables audio clearly and keeps
  text mode.

**Untested / limitations:**
- Real `wss://api.openai.com/v1/realtime` with an official `OPENAI_API_KEY`
  (no key in test host). Event/field handling follows public protocol; exact
  server behavior for text-only sessions, tool calls, and audio should be
  smoke-tested with your key (start with `--dry-run`).
- Real microphone/speaker hardware and the audio helper's capture/playback loop
  (no audio device in this container; `helpers/live_audio.py --play` not
  exercised against a real sink).
- TLS/WebSocket transport relies on Blood 0.0.19's `http.WsConn`/TLS stack
  (pre-alpha/unaudited).
- No Gemini Live/Qwen Live provider yet (`--provider` currently accepts OpenAI
  Realtime; the session interface is intentionally event-based so another
  provider can be added alongside `realtime.blood`).
- Not a WebRTC video stream: frames are tagged screenshots streamed adaptively
  (change-paced), like open-skydive's visual stream, not continuous 30 fps video.
- Audio is chunked one-shot subprocesses, not a low-latency duplex player; echo
  cancellation/barge-in relies on `server_vad` and provider behavior.
