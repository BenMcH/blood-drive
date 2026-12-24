# Persistent overlays, text annotations, and emergency stop

This document covers the click-through annotation overlay daemon (Linux
Wayland layer-shell and macOS AppKit), the on-screen text annotation action,
and the emergency-stop / takeover path (`blood-drive stop` and optional global
hotkey helpers).

## 1. Persistent overlay daemon

### 1.1 Process model

`helpers/bd-overlay` (Linux, `zwlr_layer_shell_v1` + Cairo) and
`helpers/macos/bd-macos-overlay` (macOS, transparent AppKit window) run as one
long-lived daemon per user/session instead of spawning a one-shot window per
annotation call.

- `blood-drive annotate`, MCP `desktop_annotate`, and the agent loop send
  newline-delimited text commands to the daemon over a Unix domain socket and
  return.
- The first annotation call auto-starts the daemon in the background (detached
  through `/bin/sh`) with a minimal environment; later calls reuse it.
- Annotations **accumulate** across calls. `clear` removes all shapes
  immediately and redraws a transparent layer without restarting the daemon.
- `blood-drive stop` / MCP `desktop_stop` send `clear` and shut the daemon down
  (the next annotation auto-starts a fresh one).
- If the compositor destroys the overlay layer surface (session end/logout) or
  the daemon receives `SIGTERM`/`SIGINT`, it exits and removes its socket file.
- The daemon exits after an idle timeout (default 900 s, reset by commands;
  `BLOOD_DRIVE_OVERLAY_IDLE_SECONDS`, `0` disables).

### 1.2 Socket path and security

Default control socket:

- `$XDG_RUNTIME_DIR/blood-drive-overlay.sock`
- fallback when `XDG_RUNTIME_DIR` is unset:
  `$TMPDIR/blood-drive-$USER/overlay.sock` (or `/tmp/...`)
- override: `BLOOD_DRIVE_OVERLAY_SOCKET`

The daemon creates a missing parent directory with mode `0700` (an existing
runtime directory is left as is), binds the socket with `umask 077` and chmods
it to `0600`, and removes a stale socket only after a connect probe fails. If
another daemon already answers on the socket, the newly spawned daemon exits
successfully.

The daemon is started with an explicit minimal environment (`PATH`, `HOME`,
`USER`, `LOGNAME`, `TMPDIR`, `XDG_RUNTIME_DIR`, `WAYLAND_DISPLAY`, `DISPLAY`,
`XDG_CURRENT_DESKTOP`, `XDG_SESSION_TYPE`, `LANG`). Provider keys such as
`OPENAI_API_KEY` / `BLOOD_DRIVE_API_KEY` and other parent variables are never
passed to it.

Helper binary override:

- Linux: `BLOOD_DRIVE_OVERLAY_HELPER` (default `helpers/bd-overlay`)
- macOS: `BLOOD_DRIVE_MACOS_OVERLAY_HELPER` (default `helpers/macos/bd-macos-overlay`)

### 1.3 Protocol

Newline-delimited UTF-8 text over the Unix socket. Coordinates are normalized
`0..1000` over the overlay bounds (`0,0` top-left, `1000,1000` bottom-right).
Blood converts MCP/CLI pixel coordinates (relative to the current captured
view) to normalized overlay coordinates at the boundary, as for marks/arrows.

```text
mark <x> <y> <color> [ttl=<ms>] [label text...]
arrow <x1> <y1> <x2> <y2> [color] [ttl=<ms>]
draw <color> [ttl=<ms>] <x1> <y1> <x2> <y2> ...
text <x> <y> <color> [ttl=<ms>] <body with \n \t \\ escapes>
ttl <ms>
clear
ping
quit | shutdown
```

- `mark`: ring at `(x,y)`; if the label contains `box`, a rectangle is drawn
  instead. Label is the rest of the line after optional `ttl=<ms>`.
- `arrow`: line plus arrow head from `(x1,y1)` to `(x2,y2)`.
- `draw`: polyline with up to 128 points (minimum 2). Color is the first token
  after `draw`; optional `ttl=<ms>` follows.
- `text`: on-screen caption/body; supports multi-line text via decoded `\n`
  escapes (Blood escapes literal backslashes, newlines and tabs before
  sending). The box is clamped inside the output bounds.
- Colors: `blue` (default), `red`, `green`, `amber`/`yellow`/`orange`, `white`,
  `black`.
- `ttl <ms>` sets the default TTL for following shape commands on the same
  client connection (each connection resets to the daemon's `--ttl-ms`
  default). Inline `ttl=<ms>` overrides it for one shape. `0` or omitted means
  no expiry (persist until `clear`/`quit`/idle timeout).
- `clear` frees all shapes immediately.
- `ping`/`status` are accepted no-ops.
- `quit`/`shutdown` exits the daemon (overlay disappears with the process).

The one-shot command modes (`--linger-ms N`, `--file PATH`, `--cmd LINE`) are
kept for compatibility and tests; `--daemon --socket PATH` (or `--socket`) runs
the persistent daemon. `--ttl-ms N` and `--idle-seconds N` configure defaults.

### 1.4 Lifetime and TTL

- Default daemon TTL is `0` (no expiry; annotations accumulate until cleared).
  Set `BLOOD_DRIVE_OVERLAY_TTL_MS` (or legacy alias
  `BLOOD_DRIVE_OVERLAY_LINGER_MS`) to give every shape a default TTL, or use
  the JSON `ttl_ms` / `duration_ms` field on `overlay_text` for per-caption
  expiry. The daemon prunes expired shapes on a timer and redraws all outputs.
- `clear` and stop are immediate; stop also shuts the daemon down.
- `BLOOD_DRIVE_OVERLAY_IDLE_SECONDS` (default 900) exits an idle daemon; `0`
  keeps it alive until explicit quit/compositor close.

### 1.5 Click-through behavior and displays

- **Wayland (Linux)**: one `zwlr_layer_shell_v1` layer surface in the
  `overlay` layer per `wl_output`, anchored to all edges with exclusive zone
  `-1` (does not reserve space), keyboard interactivity `0` (none), and an
  empty `wl_surface` input region (`wl_surface_set_input_region`), so pointer
  and keyboard input pass through to applications below. If the compositor
  advertises no `wl_output`, one fallback surface is created with a null
  output.
- **Multiple outputs**: the daemon creates a layer surface per output present
  at startup and draws the same normalized shapes on each; there is no
  per-output coordinate model. Hotplugged outputs after startup are not
  handled until the daemon restarts.
- **macOS**: one borderless, transparent, non-activating `NSWindow` spanning
  the union of `NSScreen` frames, with `ignoresMouseEvents = YES`,
  `canBecomeKeyWindow = NO`, `canBecomeMainWindow = NO`, no shadow, screen-saver
  window level and `CanJoinAllSpaces | Stationary | FullScreenAuxiliary |
  IgnoreCycle` collection behavior. It advertises no keyboard interactivity.
- **GNOME Wayland**: GNOME (Mutter) does not implement
  `zwlr_layer_shell_v1`. `pick_overlay` selects `none` on unsupported desktop
  strings, so live annotations fail with a clear error. There is no supported
  standard always-on-top click-through window on GNOME; fallback is to annotate
  the captured frame outside the live overlay (model/UI-rendered) and/or run
  guide-only. Do not fake it with normal toplevel windows.
- **Native X11 overlay** is not implemented (the layer-shell helper requires a
  Wayland display; default X11 overlay selection is `none`); use Wayland
  wlroots/Sway/Hyprland/KDE or macOS.
- Region capture (`BLOOD_DRIVE_REGION`) currently does not remap the overlay
  window; overlay coordinates are relative to the full overlay bounds (same
  limitation as the previous one-shot helper).

## 2. On-screen text annotations

`Action` has an `OverlayText` variant (annotations only, never input):

```json
{"name":"overlay_text","x":100,"y":600,"text":"step 1\nopen Settings",
 "color":"amber","ttl_ms":1500}
```

Accepted names/aliases: `overlay_text`, `text_overlay`, `overlay_caption`,
`caption`, `say_overlay`. `text` may instead be supplied as `body` or `label`.
TTL can be `ttl_ms`, `duration_ms` or `ttl` (milliseconds; `0` = use daemon
default). `color` defaults to `blue`.

- Parsed, written, described and coordinate-converted in `types.blood`; the
  provider prompt and agent loop accept it in annotation plans.
- CLI: `blood-drive annotate --actions '[{"name":"overlay_text",...}]'`.
- MCP: `desktop_annotate` accepts it with the same dry-run/live rules as
  mark/arrow/draw/clear (`live:true` plus `--allow-live` to draw; guide-only
  mode allows annotations and still rejects all input). The annotation is
  drawn into the persistent overlay and can accumulate with existing shapes.
- Wire command generated by Blood:
  `text <x> <y> <color>[ ttl=<ms>] <escaped body>\n`.

## 3. Emergency stop / takeover

### 3.1 `blood-drive stop` and the stop flag

```sh
blood-drive stop
```

It performs three things:

1. Writes the current wall-clock timestamp (nanoseconds) to
   `$XDG_RUNTIME_DIR/blood-drive-stop` (override `BLOOD_DRIVE_STOP_FILE`).
2. Sends `clear\nquit\n` to the overlay daemon if its socket exists (clears
   annotations immediately and removes the daemon/socket).
3. Sends `{"cmd":"close"}` best-effort to the portal bridge daemon if running,
   releasing any held pointer/keyboard state and closing the portal session.

The command prints a confirmation and exits `0` even if no agent/MCP/overlay
is running (if the runtime directory/stop file path cannot be resolved or
written it exits non-zero).

Cooperative polling:

- Every `blood-drive agent` and `blood-drive mcp` process records its session
  start wall time. Before each tool/action step it reads the stop marker; a
  marker timestamp `>= session_start` means stop. Older markers from a previous
  session are ignored, so a new session starts normally after an earlier stop.
- **Agent loop**: checks before each planning step, before each action in a
  plan (including before approval/apply), and while waiting in `wait` actions
  (sleeps in 100 ms chunks). On stop it clears the overlay, releases held
  portal input, prints `stopped: emergency stop requested ...`, and exits
  `130`.
- **MCP server**: `run_tool` rejects any tool except `desktop_status` and
  `desktop_stop` once the stop marker is current, returning a tool result with
  `isError:true` and text `stopped by emergency stop`; `desktop_act` also
  checks between actions and returns `status:"stopped"`. `desktop_stop` itself
  remains callable and clears the overlay/releases input. `ping` stays
  responsive.
- **Limits**: checks are cooperative. A single blocking OS call (for example
  an in-flight provider HTTP request or a long capture) is not interrupted
  mid-call, but stop is observed immediately when it returns, before any further
  action executes. An approval prompt waiting on stdin still requires input;
  pressing Ctrl+C (or `blood-drive stop` from another terminal then answering
  the prompt) ends the agent. There is no kernel-level preemption of a stuck
  helper process; held input is released by helpers on normal completion or by
  the portal `close` request on stop.

### 3.2 Linux X11: double-Esc helper

`helpers/bd-x11-stop.c` is an optional X11 helper using `XGrabKey` on the root
window:

```sh
sh helpers/build-x11-stop.sh          # needs libx11-dev / XKBlib (clang or gcc)
helpers/bd-x11-stop                    # defaults to `blood-drive stop`, 1000 ms window
helpers/bd-x11-stop --bin /path/to/blood-drive --window-ms 1000 --once
```

Two Escape presses within 1000 ms execute `<bin> stop`. Autorepeat is
suppressed (XKB detectable autorepeat). It works for native X11 clients only;
on Wayland/XWayland it only observes Escape while an XWayland client has focus,
so it is not a Wayland solution. Because it grabs Escape globally while
running, all X11 apps lose normal Escape handling while the helper is active;
use it only as an explicit opt-in emergency-stop session tool. Verified under
Xvfb + xdotool in `scripts/stop-e2e.sh`.

### 3.3 Linux Wayland: compositor hooks

Wayland clients cannot install global key grabs. Bind a compositor shortcut to
`blood-drive stop` (the helper does not modify your compositor config
silently):

- **Sway**: add to your config and reload:
  `bindsym $mod+Escape exec blood-drive stop` (or `bindsym --no-warn Escape exec
  blood-drive stop` if you accept capturing Escape for the double-press window
  yourself or a wrapper script).
- **Hyprland**: `bind = SUPER, ESCAPE, exec, blood-drive stop` (or a chord such
  as `SUPER SHIFT, ESCAPE, exec, blood-drive stop`), then `hyprctl reload`.
- **river**: `riverctl map normal Mod4 Escape spawn 'blood-drive stop'`.
- **KDE Plasma**: System Settings → Shortcuts → Custom → Command
  `blood-drive stop` (or a KWin shortcut).
- **GNOME**: Settings → Keyboard → Custom Shortcuts with command
  `blood-drive stop` (no compositor bind CLI without a shell extension); if no
  stop shortcut is configured, run guide-only (`--guide-only` or
  `BLOOD_DRIVE_GUIDE_ONLY=1`) so input is refused, and use `desktop_stop`/Ctrl+C.
- The GlobalShortcuts portal (GNOME 48+/KDE/Hyprland) could register a stop
  shortcut but is not implemented or relied upon here; compositor binds are the
  documented path.

### 3.4 macOS: optional global event tap

`helpers/macos/bd-macos-stop.m` (built by `sh helpers/macos/build-helper.sh` as
`helpers/macos/bd-macos-stop`) installs a `CGEventTap` on `keyDown`:

- Two Escape key presses within 1000 ms run `<bin> stop` (default
  `blood-drive`, `--bin PATH`, `--window-ms N`, `--once`).
- Requires **Accessibility** permission (grant to the terminal/app launching
  the helper; macOS may also require **Input Monitoring**) and relaunch. The
  helper exits code `3` with a clear message if not trusted or if the tap cannot
  be created. Escape is observed but not suppressed.
- Like all macOS helpers, it is implemented but not compiled/run on real macOS
  hardware in this repository (see `docs/MACOS.md`). Without it, run
  `blood-drive stop` from a terminal/Shortcuts/Automator hotkey or Ctrl+C the
  agent.

## 4. Environment variables

| Variable | Default | Purpose |
| --- | --- | --- |
| `BLOOD_DRIVE_OVERLAY` | auto (`layer-shell` on Wayland wlroots/KDE, `macos-overlay`, `none` on GNOME) | overlay backend override |
| `BLOOD_DRIVE_OVERLAY_HELPER` | `helpers/bd-overlay` | Linux overlay daemon binary |
| `BLOOD_DRIVE_MACOS_OVERLAY_HELPER` | `helpers/macos/bd-macos-overlay` | macOS overlay daemon binary |
| `BLOOD_DRIVE_OVERLAY_SOCKET` | `$XDG_RUNTIME_DIR/blood-drive-overlay.sock` | daemon control socket path |
| `BLOOD_DRIVE_OVERLAY_TTL_MS` | `0` (no expiry) | default per-shape TTL passed to daemon |
| `BLOOD_DRIVE_OVERLAY_LINGER_MS` | unset | legacy alias used only when `BLOOD_DRIVE_OVERLAY_TTL_MS` is unset (old one-shot default was 4000) |
| `BLOOD_DRIVE_OVERLAY_IDLE_SECONDS` | `900` | idle shutdown timeout for daemon (`0` disables) |
| `BLOOD_DRIVE_STOP_FILE` | `$XDG_RUNTIME_DIR/blood-drive-stop` | stop marker path |
| `BLOOD_DRIVE_MCP_ALLOW_LIVE` / `--allow-live` | off | MCP live opt-in (unchanged) |
| `BLOOD_DRIVE_GUIDE_ONLY` / `--guide-only` | off | refuse input, allow capture/annotations |

## 5. Verification

Verified on the Linux test host:

- `BLOOD_CPU=generic blood check`, `blood test` (41 tests including
  `overlay_text` parsing/encoding/pixel conversion/aliases, overlay command
  formatting, stop timestamp comparisons, MCP annotate/stop semantics),
  `blood lint`, `blood build --release -o blood-drive`.
- `sh scripts/wayland-e2e.sh` in headless Sway: persistent daemon reuse (same
  PID across calls), socket mode `0600`/runtime dir `0700`, daemon environment
  excludes provider key sentinels, annotation accumulation across calls,
  on-screen text rendering, per-caption TTL expiry while marks/arrows remain,
  immediate `clear`, and `blood-drive stop` clearing the overlay, exiting the
  daemon and removing the socket.
- `sh scripts/stop-e2e.sh`: `blood-drive stop` interrupts a running fake agent
  loop during a `wait` action (exit `130`), an MCP server polls the stop flag
  and rejects a live `desktop_act` with `isError:true`, and the X11 double-Esc
  helper triggers `<bin> stop` under Xvfb + xdotool.
- `sh scripts/e2e_fake_agent.sh`, portal Python tests, `scripts/portal-e2e.sh`.

Not verified here:

- macOS helper compilation/behavior on real macOS hardware (`bd-macos-overlay`
  daemon, `bd-macos-stop` event tap, permissions).
- Real GNOME/KDE Wayland desktop with layer-shell (headless Sway only).
- Wayland GlobalShortcuts portal, multi-output physical hotplug, X11 native
  overlay.
