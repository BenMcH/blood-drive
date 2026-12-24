# Portal bridge: RemoteDesktop input + ScreenCast/PipeWire frames

`helpers/portal_bridge.py` is the Python (PyGObject/Gio) helper behind the Linux
`portal` input backend and the `portal-stream` / `portal-screenshot` capture
backends. It implements the xdg-desktop-portal handshake from
[`LINUX_WAYLAND.md`](LINUX_WAYLAND.md) §2 with a single persistent session per
user session.

## Dependencies

- `python3` + `python3-gi` (`Gio`/`GLib`) for screenshot and RemoteDesktop input.
- A running session D-Bus and portal backend:
  GNOME/KDE expose RemoteDesktop; `xdg-desktop-portal-wlr` 0.7.1 exposes
  ScreenCast only (no RemoteDesktop input).
- Live frames additionally need GStreamer 1.0 Python bindings
  (`gir1.2-gstreamer-1.0`), `pipewiresrc` (`gstreamer1.0-pipewire`),
  `videoconvert`/`appsink` (`gstreamer1.0-plugins-base`), and `pngenc`
  (`gstreamer1.0-plugins-good`) or `GdkPixbuf` (`gir1.2-gdkpixbuf-2.0`) for PNG
  encoding. Without GStreamer the helper still authorizes for input and returns
  a clear `capture_unavailable` error for `frame`; screenshot mode keeps working.

The Blood side starts the helper with an explicit minimal environment
(`PATH`, `HOME`, `XDG_RUNTIME_DIR`, `DBUS_SESSION_BUS_ADDRESS`,
`WAYLAND_DISPLAY`, `DISPLAY`, `XDG_CURRENT_DESKTOP`, `XDG_SESSION_TYPE`, `LANG`,
`PYTHONUNBUFFERED=1`, `PYTHONDONTWRITEBYTECODE=1`). Provider keys and other
parent environment variables are not passed to the helper.

## Permission flow / handshake

1. Probe `ScreenCast`/`RemoteDesktop` `version` and `Available*` properties.
2. Request devices (`keyboard|pointer` = 3 by default) and `MONITOR` source;
   intersect with what the backend advertises. If RemoteDesktop is unavailable
   an explicit input request fails `unsupported`; capture-only (`devices: 0`)
   still works on ScreenCast-only backends.
3. `CreateSession` (RemoteDesktop if devices requested, otherwise ScreenCast)
   with letter-prefixed `handle_token`/`session_handle_token`.
4. `SelectDevices` (when devices requested) → `SelectSources` on the same
   session (`types: MONITOR`, `multiple: false`, `cursor_mode: hidden` when
   supported) → `Start` on the session interface, waiting up to 180 s for the
   user's permission dialog.
5. Subscribe to `Session.Closed` immediately after session creation. Parse the
   single stream node id, logical `size`, optional `position`/`id`/`mapping_id`/
   `pipewire-serial`; reject non-monitor or malformed streams.
6. If GStreamer capture is available, call `OpenPipeWireRemote` (with a
   `Gio.UnixFDList`) and keep the returned fd for the session. Failure is
   reported in `pipewireError` without breaking input-only use.

Portal dialogs are user-mediated. On cancel/timeout the request is closed with
`Request.Close`, any created session is closed with `Session.Close`, and no
partial state is kept. On `Session.Closed` the helper releases held inputs,
closes the capture pipeline/fd, marks the session revoked, emits a `revoked`
event, and refuses further input until a fresh `authorize` call.

## Input mapping

- View/frame pixel coordinates are mapped linearly into the selected stream's
  logical space: `stream_x = (x - view.x) / view.width * stream.width` (same for
  y). The captured frame aspect ratio must match the stream logical aspect
  ratio (5% tolerance); out-of-range points and mismatches are rejected
  fail-closed.
- `NotifyPointerMotionAbsolute` targets the stream node id from this session.
  Only the portal-selected monitor stream can be addressed; multi-monitor
  global coordinates are not invented.
- Buttons: left/right/middle → evdev `272`/`273`/`274`; pressed buttons are
  tracked and released on click end, drag error, close, and revocation.
- Scroll: `NotifyPointerAxisDiscrete` axis 0 vertical / 1 horizontal with
  `sign(delta) * max(1, round(abs(delta)))`; if the backend rejects discrete
  axis calls the helper falls back to `NotifyPointerAxis` with 15 units per
  step.
- Keyboard: `NotifyKeyboardKeycode` with an evdev US-QWERTY table plus
  automatic Shift for uppercase/symbols; named keys (Enter/Tab/Esc/F-keys/…)
  and modifier combos (`ctrl+shift+c`) are supported. Non-ASCII characters use
  `NotifyKeyboardKeysym` (Latin-1 keysym or `0x01000000 | codepoint`).
  Keyboard injection requires the portal to grant the keyboard device.

## Helper protocol

Newline-delimited JSON on stdin/stdout (`serve`) or a `0600` Unix socket at
`$XDG_RUNTIME_DIR/blood-drive-portal.sock` (`daemon --socket PATH
[--idle-seconds N]`). The daemon is started on demand by Blood, keeps the
portal session across separate CLI invocations, and exits after its idle
timeout (default 900 s) or a `shutdown` command. Requests carry optional `id`;
responses echo it and always include boolean `ok` (or `type:"event"` lines for
asynchronous revocation):

| Request `cmd` | Fields | Success response |
| --- | --- | --- |
| `ping` | — | `version`, `protocol` |
| `probe` | — | `probe` object (read-only; never activates the portal) |
| `authorize` | optional `devices`, `sourceTypes`, `cursorMode`, `parentWindow`, `persistMode`, `restoreToken` | `sessionHandle`, `devices`, `streams`, `restoreToken`, `pipewireCaptureAvailable`, `pipewireError` |
| `input` | `action` + `view` | `ok:true` (first use auto-authorizes unless revoked) |
| `frame` / `capture` | optional `timeoutMs` | `width`, `height`, `format:"png"`, `nodeId`, `dataBase64` |
| `status` | — | authorization state, held inputs, frame size |
| `close` | — | releases held inputs, closes pipeline/fd and session |
| `shutdown` | — | `close` then exits the daemon/serve loop |
| low-level: `pointer_motion_absolute`, `pointer_button`, `pointer_axis`, `keyboard_keycode`, `keyboard_keysym`, `keyboard_text` | see helper | `ok:true` |

Errors use `{"ok":false,"code":"...","message":"..."}` with codes such as
`permission_denied`, `user_denied`, `unsupported`, `not_authorized`, `revoked`,
`timeout`, `capture_unavailable`, `geometry_mismatch`, `out_of_bounds`,
`invalid_input`, `invalid_json`, `unknown_command`, `dependency_missing`.
Binary frames are base64 PNG inside JSON; diagnostics go to stderr only.

Legacy one-shot commands remain: `screenshot` writes raw PNG bytes to stdout;
`probe`/`--probe` prints capability JSON.

## Verification (Ubuntu 24.04 container, packages installed for the test)

Installed via apt: `xdg-desktop-portal`, `xdg-desktop-portal-wlr`, `pipewire`,
`wireplumber`, `gstreamer1.0-pipewire`, `gstreamer1.0-tools`,
`gstreamer1.0-plugins-base`, `gstreamer1.0-plugins-good`,
`gir1.2-gstreamer-1.0`, `gir1.2-gdkpixbuf-2.0`, `dbus-x11`, `foot` (sway/grim
were already present).

Passed:

- `python3 tests/test_portal_bridge.py` — 20 unit tests: coordinate/scale
  mapping, bounds/aspect rejection, scroll/key mapping, unicode keysyms,
  permission checks, held-input cleanup on error/close, revocation,
  fake-appsink frame decode/timeout/aspect rejection, protocol validation.
- `dbus-run-session -- python3 tests/test_portal_fake.py` — 4 tests against
  `tests/fake_portal.py`: CreateSession → SelectDevices → SelectSources → Start
  → OpenPipeWireRemote handshake, exact `Notify*` arguments, screenshot flow,
  capture-only permission mode, SIGUSR1-driven revocation event + fresh
  reauthorization, daemon session persistence across connections.
- `sh scripts/portal-e2e.sh` — Blood CLI (`blood-drive` release binary) with a
  fake portal: one daemon session across separate `move`/`click`/`type`/`key`/
  `scroll`/`drag` CLI invocations (one CreateSession), portal-screenshot
  `observe`, clear `capture_unavailable` error from portal-stream when
  `OpenPipeWireRemote` is unsupported, and `/proc/<pid>/environ` proof that
  provider keys are absent from the helper daemon environment.

Not verified end-to-end in this container:

- Live GNOME/KDE RemoteDesktop permission dialogs and injection.
- Real PipeWire frames: `Gst` 1.24.2 with `pipewiresrc`/`videoconvert`/
  `appsink`/`pngenc` is detected, and frame extraction is unit-tested with a
  fake appsink, but a real portal PipeWire stream was not produced here.
- Headless `sway` + `xdg-desktop-portal-wlr` 0.7.1 / `xdg-desktop-portal`
  1.18.4: the helper probe sees `ScreenCast` v5 (`AvailableSourceTypes=1`,
  `AvailableCursorModes=3`) and no `RemoteDesktop`; `Start` fails on the portal
  side (`A backend call failed: Operation not permitted` /
  `xdg-desktop-portal-wlr: unable to receive a valid format from
  wlr_screencopy` in this headless pixman setup), and this frontend build did
  not expose the `Screenshot` or `RemoteDesktop` portal interfaces. This is
  recorded as an environment/xdp-wlr limitation, not a helper pass.

## Session lifetime notes

- The daemon holds one portal session per user session; actions in separate
  `blood-drive` invocations reuse it. Closing/revoking the portal dialog ends
  that session and requires a new authorization prompt.
- `restoreToken` is returned in `authorize` and accepted by `authorize` on a
  later session, but Blood does not persist tokens to disk. Store them outside
  the repo if you add persistence; treat them as session-scoped secrets.
- The daemon socket is created with mode `0600`; stale sockets are removed only
  after a liveness probe fails.
- `blood-drive stop` sends a best-effort `{"cmd":"close"}` to a running portal
  daemon to release any held pointer/keyboard state and close the portal
  session; see [`OVERLAYS.md`](OVERLAYS.md) §3.1.
