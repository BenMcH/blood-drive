# Skydive reverse-engineering notes

Reference study for `blood-drive`: what OpenAI's Skydive does publicly, what the
open-source `open-skydive` community reimplementation does, and what we should
build in Blood. No OpenAI executable, artwork, private protocol, credential or
source file is included or needed.

## 1. Sources and evidence boundary

- Public launch page (Dec 2026): <https://openai.com/index/meet-skydive/> (copy
  studied at `/tmp/skydive.html`; updated Dec 18, 2026 for Windows).
- Help Center: "Using Skydive on Mac and Windows",
  <https://help.openai.com/en/articles/20001745-using-skydive-on-mac-and-windows>.
- Safety addendum: GPT-6.1 Terra system card §10 "Skydive",
  <https://deploymentsafety.openai.com/gpt-6-1-terra/skydive>.
- Community reference checkout: `/tmp/open-skydive` (Apache-2.0; studied, not
  copied). `docs/observations.md` records official-app inspection metadata.
- Blood-drive endpoint probes are in `PROVIDERS.md`; no OpenAI account,
  credential, private endpoint or official app was used here.

Legitimate work: public docs, own-account black-box testing, static inspection
of distributed artifacts for inventory/import names, and studying the
open-source reference. Out of scope: credential/token extraction, defeating
auth/region/usage gates, private protocol replay, bypassing safety safeguards,
copying assets/code, or redistributing OpenAI binaries.

## 2. Publicly observable Skydive behavior

### Session model and input

- Launched from the ChatGPT desktop app macOS/Windows (sidebar, dock icon, or
  global shortcut). Mac default shortcut is `Control+Space`; shortcut is
  configurable. Mac requires macOS 26+.
- Mac permissions are split: Screen Recording (see screen), Accessibility or
  Device Control and Data Access (click/type), and optional Microphone.
- User can type or speak; `Command+D` switches Voice/Typing on Mac; mic can be
  muted for typing. New instructions can be given mid-task ("keep the bar
  chart, put the legend on the right"). Skydive can start working before the
  user finishes speaking.
- Floating panel opens top-center on Mac (draggable to top corner); `X`
  minimizes, `Stop` ends the task, `Stop Skydive` in sidebar ends it.

### Real-time perception and output

- Live video feed of the entire desktop streams continuously, including while
  actions run, instead of a request/screenshot/request loop.
- Voice is streamed into the model as audio tokens.
- Skydive can emit on-screen text, drawings, pointers, and annotations on a
  click-through overlay (e.g. circle a control while teaching); users can ask
  it to clear marks or hover a mark and click its `X`. Users can customize
  overlay text/background color by asking.
- Any overlay output is click-through, can include pointers/marks/arrows/text,
  and can be cleared by asking or via a drawing's `X`.

### Speed and controls

- Public claim: >10× faster than previous computer-use; 17× faster response on
  Default and 26× on Fastest; OSWorld 2.1 ~2 minutes/task vs ~11 minutes.
- Two independent speed settings: **Model speed** (`Default`, and `Fastest`
  for Pro 500) and **Action speed** (`Deliberate`, `Balanced`, `Fast`).
- Human priority: moving the mouse or typing can pause Skydive; the launch
  page says user inputs always take priority. Help Center nuance: some actions
  may continue, and if the pointer stops moving Skydive may take control again.
- Stop controls: on-screen `Stop` button, `Esc` twice within 1 second on Mac
  (use `Stop` if the text field is focused, because `Esc` can clear the
  draft), or the session shortcut. Stopping ends the current task.
- Consequential actions (e.g. sending a message, permanently deleting files)
  trigger review and a few-second pause before execution.

### Safety, privacy, availability, limits

- Safety stack is two-tier/synchronous per system card: fast first-tier probes
  escalate to a second-tier reasoning monitor; auto-review and misalignment
  monitors run before a flagged response/action proceeds.
- No retention of screen video or mic audio from the Skydive app; no training
  on Skydive-app data. Transcripts, a text screen summary, and action records
  may be retained when safety checks flag a concern.
- Availability at launch: macOS Pro 100/200/500 (excluding EEA, UK,
  Switzerland) and Business Premium globally; Windows added Dec 18, 2026.
- Usage is shared with ChatGPT Work and Codex while typing/listening/acting;
  background listening counts. Notices at 10–40%; first pause at 50% of 5-hour
  or weekly allowance asks to continue. At 100% with credits, Skydive asks
  before paid continuation (`Default` ≈ 50 credits/min; `Fastest` costs more).
  Without credits and out of allowance, the session ends.
- Limits: app/website render delays and app-imposed input-rate limits still
  bound real speed.

## 3. Official macOS app evidence (`/tmp/open-skydive/docs/observations.md`)

- Distributed arm64 ZIP inspected against Homebrew cask digest; outer SHA-256
  `ffde48e7…e28103`; inner app self-identified as **Skydive
  26.1213.1002518**; arm64 executable SHA-256 `c6dfa0ab…5dcf172`.
- REA inventory found a nested app with native executable, `Info.plist` and
  `LiveKitWebRTC.framework`; executable declares **77,221 function starts**
  (a table count, not a performance/call-path claim).
- Local metadata names included `ScreenCaptureKit`,
  `LiveKitWebRTC`, `PhysicalInputMonitor`, `DesktopDrawingOverlay`, and
  `HeldInputRelease`.
- Seven Electron-archive integrity contradictions were recorded but no
  behavior was inferred from them. No authenticated Skydive session was
  observed; the author did not test official runtime behavior. Those public
  names are consistent with: native screen capture, WebRTC media, physical
  input/pointer monitoring, desktop overlay, and held-input release on stop.

## 4. How `open-skydive` implements the behavior

| Concern | Module / behavior (reference) |
| --- | --- |
| Capture loop | `desktop/visual-stream.mjs`: single-flight slot, starts at 100 ms while moving (`movingMs` L4), backs off to 800 ms idle (L5), hashes frames to avoid resends, samples in `#sample` L111–132. `desktop/capture.mjs` `snapshotWithMeta` L367 hides overlay during capture, captures selected display/region, crops/resizes and masks panel bounds; JPEG quality 78/90. |
| Provider vision loop | `desktop/vision.mjs` `infer` L176 builds OpenAI Responses request (`instructions`, `text.format: json_object`, `input` with `input_text` + `input_image`, `detail: high`), parses `output_text`; `desktop/chat-vision.mjs` `planChatVision` L118 is the Chat Completions path; `desktop/text-model.mjs` handles OCR/structured text plans. |
| Streaming / live | `desktop/openai-realtime.mjs` L272: WebSocket `wss://api.openai.com/v1/realtime?model=…`, sends `session.update` on open, `input_audio_buffer.append` (L642), frames as `conversation.item.create` with `input_image` (L676), tool calls via `propose_desktop_actions`. `desktop/live/session.mjs` L89 is the shared Gemini/Qwen live session; `desktop/live/providers/gemini.mjs` and `qwen.mjs` provide endpoints/protocols; `desktop/live/tools.mjs` defines `propose_desktop_actions` and single-interaction validation. |
| Decisions & verification | `desktop/dual-brain.mjs`, `decision-provider.mjs`, `valen-decision.mjs`, `desktop/goal-check.mjs`: independent target/risk checks (default Valen `valen-4b` in dual mode), `skydive_decide`/`verify` MCP wrappers. `desktop/capture.mjs` `revalidateAction` L264 checks target still matches after approval and before executing; `needsReview`/safety floor classify risk. |
| Overlay | `desktop/main.mjs` L2597 creates a transparent overlay `BrowserWindow`, sets `setContentProtection`, `setIgnoreMouseEvents(true, {forward:true})`, `setAlwaysOnTop(…, 'pop-up-menu')`, all-workspaces. `ui/overlay.mjs` `applyOverlayAction` L113 renders pointer/clicks/annotations; `ui/ink.mjs` draws shapes. `overlayCaptureGuard` hides overlay from capture so it does not feed back into vision. |
| Approval & takeover | `src/actions.mjs` `needsReview` L612; `src/safety-floor.mjs` `evaluateApproval` L535 (unwaivable safety floor + `askPolicy` always/smart/turbo; `visibleOnly` overlay/wait/done actions never need approval). `src/session.mjs` `ask` L1307 exposes approval with optional countdown (default `COUNTDOWN_MS=2500`), `review` L1291 accepts/rejects, `escape` L1029 requires two Esc within 1000 ms, `takeOver` L1060 pauses on user input and invalidates approvals. `desktop/control.mjs` samples physical pointer/keyboard, injects input, detects takeover and restores held inputs. |
| MCP bridge | `desktop/mcp.mjs` L242 defines 7 `skydive_*` tools; L1086 stdio server (newline JSON, request tracking, immediate ping/cancel/stop); L181 loopback bridge client with bearer auth; desktop app writes private `bridge.json` `{pid,port,token,startedAt}` or accepts `SKYDIVE_MCP_PORT`/`SKYDIVE_MCP_TOKEN`. No silent fallback from shared bridge to full-screen capture. |
| Wayland portal | `desktop/wayland.mjs` + `desktop/wayland-portal.py`: helper speaks newline JSON over stdio; probes PyGObject/GStreamer; authorizes `org.freedesktop.portal.RemoteDesktop` + `ScreenCast`; captures BGRA frames over PipeWire (`PipeWireGrabber` L193), sends pointer motion/button/axis/keysym via portal, stores optional restore token, reports `Session.Closed` and exits immediately on revocation. Degrades to guide-only when focus/emergency-stop can't be proven. |
| Native input | X11: `desktop/x11.mjs` `openX11` L645 uses XTest (`XTestFakeMotionEvent/ButtonEvent/KeyEvent` L496–498) + X input state/window stack/occlusion; macOS: `desktop/macos.mjs` `openMac` L459 uses Quartz/CGEvent and `CGEventPost` L270 plus AppleScript/accessibility helpers; Windows: `desktop/windows.mjs` `openWindows` L285 uses `SetCursorPos`/`SendInput` with DPI-aware virtual-desktop coordinates and UIA focus/verification. Linux AX is via `ax-linux.mjs` (AT-SPI), macOS `ax-macos.mjs` (AXUIElement), Windows `ax-windows.mjs` (UIA). |
| Guide-only mode | `src/actions.mjs` `visibleOnly`: `mark, arrow, draw, clear, wait, movePanel, done`; `control.mjs` rejects actuating actions when `cfg.guide` and never injects input. Walkthrough UI can highlight one next step and verify completion. |

## 5. Feature → module → blood-drive plan

| Skydive feature | open-skydive equivalent | blood-drive MVP (Blood) | Later |
| --- | --- | --- | --- |
| Live desktop video | `visual-stream.mjs` + `capture.mjs` hash/adaptive loop | Backend `linux_capture`: single-flight capture loop (moving ~100–200 ms, idle backoff), frame hash/diff, JPEG/PNG data URL; one monitor/last screenshot per turn. No frame persistence. | WebRTC/LiveKit or provider live video stream; multi-monitor native capture; region sharing crop. |
| Streamed voice/audio | Local streaming ASR + `openai-realtime.mjs` / `live/session.mjs` | Push-to-talk or typed request only; optional local ASR is out of MVP. | Streaming microphone tokens + VAD/barge-in; OpenAI Realtime / Gemini Live / Qwen Live provider adapters behind one session interface. |
| Overlay annotations | transparent click-through `BrowserWindow` + `ui/overlay.mjs` | Action/annotation model + CLI/stdio JSONL events; optional simple SVG/PNG overlay on X11 later in MVP if cheap. | Native click-through overlay layer (X11 shape/ARGB, Wayland layer-shell/portal, macOS/Windows). Clear-on-stop. |
| Speed / batching | 0..1000 coords, single interaction, streaming JSON parse, adaptive capture | Normalized 0..1000 coordinates, capped 1–8 actions (MVP can accept one interaction per turn), short prompts/history (last 12 steps), async action queue. | Streaming model output execution, predictive next-frame capture, dual-brain fast path, action-speed tweening. |
| User priority / takeover | physical input sampler + `takeOver` + held-input release | Stop/cancel token checked before every action; optional pointer/key sampler in Linux backend to pause agent on user input. | Global takeover on all platforms, release held keys/buttons, resume only on explicit command. |
| Stop (`Esc` twice / button) | `session.escape` 1000 ms window + on-screen stop | `SIGINT`/stop endpoint/MCP `desktop_stop` cancels queue, clears overlay, releases held input; document Esc-twice for GUI mode. | Global shortcut + on-screen stop + double-Esc on Mac/Windows/Linux desktop shell. |
| Approval before consequential actions | `evaluateApproval`, safety floor, review UI, optional 2.5 s countdown | Dry-run default; explicit approval gate/policy for `click`, `double_click`, `right_click`, `drag`, `type`, `key`; overlay/wait/scroll/move may auto-run per policy; block secrets/terminal/payment/destructive patterns. | MCP/bridge approval UI with countdown, grouped approvals, dual-decider risk check, verification after action. |
| Real-time safety | synchronous two-tier monitors at provider + local safety floor | Local validator + hard safety floor before dispatch; optional second-provider verifier for high-risk actions. | Independent dual-brain locator/risk check, goal verifier, audit log (redacted). |
| MCP interface | `desktop/mcp.mjs` stdio server + loopback bridge | Implement `docs/MCP.md` tool surface over stdio, dry-run default, `desktop_status/observe/annotate/act/stop`. | `desktop_locate/verify`, `agent_run/poll`, TCP bridge with token and private discovery file. |
| Platform input | X11 XTest, macOS CGEvent, Windows SendInput, Wayland portal helper | Linux X11 backend first (`xtst`/`xdotool`-class input or native FFI behind `linux_*.blood`); guide-only/dry-run if unavailable. | Wayland portal helper (D-Bus RemoteDesktop/ScreenCast + PipeWire), macOS Quartz, Windows SendInput/UIA; AX trees per platform. |
| Usage/limits | app-level budget + usage metadata | BYO-token budget counters (requests/tokens/time), local pause prompt, never hard-code plan limits. | Shared multi-provider usage/quota ledger, realtime cost estimate. |

## 6. What can and cannot be reverse-engineered

Legitimate for blood-drive:
- Behavioral specs from public announcement/help center/system card.
- Public artifact inventory and import/class names as in `observations.md`.
- Open-source reference architecture and protocol patterns (rewritten in Blood,
  respecting Apache-2.0 attribution where code is reused; no wholesale copy).
- Own-account API behavior against documented provider endpoints and our own
  generated screenshots.

Not legitimate / not attempted:
- Extracting or using ChatGPT/Skydive cookies, tokens, auth files or signing
  keys; impersonating the official desktop client.
- Bypassing auth, paywall, region, usage limits or safety/approval checks.
- Replaying private OpenAI endpoints/protocols or LiveKit credentials.
- Copying OpenAI binaries, icons, artwork, prompts, or code from the official
  app; redistributing official artifacts.
- Claiming parity with official latency/safety numbers; those are unverified
  for our implementation.
