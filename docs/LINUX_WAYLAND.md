# Linux (Wayland) backend design for blood-drive

Scope: actionable design for a Linux desktop backend (capture -> model -> input loop) starting
with Wayland, with X11/XWayland fallbacks. Design stance is **fail-closed**: never claim or inject
an input capability that the host cannot actually provide, and require a verified emergency stop
before enabling any input.

This document is a design/probe reference only. It does not require installing anything on the
current host and does not copy code from the reference checkout (`/tmp/open-skydive`, Apache-2.0);
the portal sequence below is summarized from its behavior and from the public xdg-desktop-portal
interfaces.

Implemented helper protocol, session lifetime, mapping details, dependencies and
test results: see [`PORTAL_BRIDGE.md`](PORTAL_BRIDGE.md).

---

## 1. Capability matrix

Versions referenced are what Ubuntu 24.04 ships (`xdg-desktop-portal 1.18.4`, `xdg-desktop-portal-gnome
46.2`, `xdg-desktop-portal-kde 5.27.11`, `xdg-desktop-portal-wlr 0.7.1`, `sway 1.9`). Newer
compositors/portals add capabilities noted in the footnotes. Always probe at runtime.

| Capability | GNOME / Mutter | KDE Plasma / KWin | wlroots (Sway/river) | Hyprland (xdp-hyprland) | X11 native | XWayland inside Wayland |
|---|---|---|---|---|---|---|
| Portal ScreenCast + PipeWire capture | Yes (monitor/window/virtual) | Yes | Yes via `xdg-desktop-portal-wlr` (monitor/window; chooser required) | Yes via `xdg-desktop-portal-hyprland` | No (use X11 capture) | Not a reliable global capture path |
| Portal RemoteDesktop (pointer/buttons/keys) | Yes (RD v2) | Yes (RD v2) | No on 0.7.1/0.8; recent `xdp-wlr` master adds virtual-input RemoteDesktop (probe it) | No (xdp-hyprland has ScreenCast/GlobalShortcuts/InputCapture, not RemoteDesktop) | No (use XTest) | No |
| Absolute pointer | Portal `NotifyPointerMotionAbsolute` (needs stream id) | Portal (needs stream id) | `zwlr_virtual_pointer_v1.motion_absolute` or uinput | virtual pointer if advertised, else uinput | XTest absolute (root coords) | XTest only reaches XWayland windows |
| Relative pointer | Portal `NotifyPointerMotion` | Portal | `zwlr_virtual_pointer_v1.motion` | virtual pointer/uinput | XTest relative | Same limits |
| Buttons / scroll | Portal `NotifyPointerButton` / `NotifyPointerAxisDiscrete` | Portal | virtual pointer button/axis | virtual pointer/uinput | XTest buttons 1/2/3 + 4/5 wheel | XWayland only |
| Keyboard / text | Portal `NotifyKeyboardKeycode`/`Keysym` (needs keyboard bit) | Portal (needs keyboard bit) | `zwp_virtual_keyboard_v1` (`wtype`), uinput | `zwp_virtual_keyboard_v1` (`wtype`), uinput | XTest / `xdotool` | XWayland focus only |
| Global Escape / hotkey | **No** GlobalShortcuts portal on GNOME 46 (added in `xdg-desktop-portal-gnome` 48+); shell extension only | GlobalShortcuts portal (5.27+) | Sway bindsym / `swaymsg` binding events; river config | GlobalShortcuts portal + `hyprctl` binds | `XGrabKey` works | `XGrabKey` returns success but misses native Wayland focus |
| Overlay annotations | **No** layer-shell (Mutter does not implement it); fallback only | Yes (`wlr-layer-shell`, KWin `layershell_v1`) | Yes (layer-shell) | Yes (layer-shell) | Override-redirect + Shape + ARGB visual | Limited |
| Click-through overlay | N/A | Yes (`wl_surface.set_input_region` empty) | Yes (empty input region) | Yes | `XShapeCombineRectangles(ShapeInput, empty)` | N/A |
| Window enumeration / geometry | No standard protocol; shell extension only; Mutter DisplayConfig for monitors; AT-SPI extents | KWin scripting / `kdotool`, KScreen (`kscreen-doctor -o`) | `swaymsg -t get_tree`/`get_outputs`, `hyprctl clients -j` (Hyprland), foreign-toplevel (river) | `hyprctl clients -j` / `monitors -j` | EWMH (`_NET_CLIENT_LIST_STACKING`, `_NET_WM_*`) via XCB | XWayland windows only |
| AT-SPI2 (read-only AX) | Yes | Yes | Yes | Yes | Yes | Yes |
| `wlr` virtual pointer/keyboard protocols | No | No (not exposed to arbitrary clients) | Yes | Keyboard yes; pointer where advertised | No | No |
| XTest (`libXtst`) | Only XWayland | Only XWayland | Only XWayland | Only XWayland | Yes | Partial: XWayland clients only, no native focus grabs |
| `/dev/uinput` | Yes if device accessible | Yes if accessible | Yes if accessible | Yes if accessible | Yes if accessible | Yes (but native Wayland still ignores XTest) |
| libei / EIS via `ConnectToEIS` | Portal RD v2; backend support in recent mutter/xdp-gnome | Portal RD v2; backend EIS in newer xdp-kde (5.27 tag has none; master does) | No (no RemoteDesktop portal) | No | N/A | N/A |
| Global pointer/key state readback, user-takeover detection | **No** (portal does not expose it) | **No** | **No** | **No** | Yes (`XQueryPointer`, `XQueryKeymap`, XRecord) | XWayland state only |
| Session revocation signal | `Session.Closed` | `Session.Closed` | `Session.Closed` (SC) | Yes | N/A | N/A |

Key conclusions:

1. **Wayland has no global input injection without either the portal (GNOME/KDE), wlroots virtual
   protocols (Sway/river/Hyprland), or `/dev/uinput` (all compositors).**
2. **Wayland has no global pointer position, key state, or foreground-window ownership API.**
   Anything that assumes X11 parity (`sample()`, `foreground()`, `activate()`, focus verification)
   must return “unknown” rather than fabricate values.
3. **Absolute pointer injection via portal requires a stream id from the same session.** There is
   no way to ask the compositor “move to global pixel (x,y)” without an authorized stream.
4. **Overlay is layer-shell on KDE/wlroots/Hyprland; GNOME requires a fallback** (annotate the
   captured frame, or no live overlay).

---

## 2. xdg-desktop-portal: ScreenCast + RemoteDesktop

### 2.1 Bus name, object path, interfaces

| Item | Value |
|---|---|
| Bus name | `org.freedesktop.portal.Desktop` (session bus) |
| Object path | `/org/freedesktop/portal/desktop` |
| ScreenCast | `org.freedesktop.portal.ScreenCast` |
| RemoteDesktop | `org.freedesktop.portal.RemoteDesktop` |
| Session | `org.freedesktop.portal.Session` at the returned `session_handle` path |
| Request | `org.freedesktop.portal.Request` at the returned request handle path |
| GlobalShortcuts | `org.freedesktop.portal.GlobalShortcuts` at `/org/freedesktop/portal/desktop` |
| Screenshot | `org.freedesktop.portal.Screenshot` at `/org/freedesktop/portal/desktop` |
| Properties | `org.freedesktop.DBus.Properties` |
| D-Bus activation | `org.freedesktop.portal.Desktop` is activatable; check `NameHasOwner` + `ListActivatableNames` first so a probe does not accidentally start it. |

### 2.2 Method signatures (exact)

All `a{sv}` are vardict options. Methods returning `o` return a **Request** object path; the real
result arrives asynchronously in `org.freedesktop.portal.Request.Response(u response, a{sv} results)`.

**`org.freedesktop.portal.ScreenCast`**

| Method | Signature | Notes |
|---|---|---|
| `CreateSession` | `CreateSession(a{sv} options) -> (o handle)` | Also available on RemoteDesktop; use one interface for the session. |
| `SelectSources` | `SelectSources(o session_handle, a{sv} options) -> (o handle)` | Options: `types` u, `multiple` b, `cursor_mode` u, `restore_token` s, `persist_mode` u. |
| `Start` | `Start(o session_handle, s parent_window, a{sv} options) -> (o handle)` | Response results: `streams` a(ua{sv}), `restore_token` s (v4). |
| `OpenPipeWireRemote` | `OpenPipeWireRemote(o session_handle, a{sv} options) -> (h fd)` | **Not** a Request; returns a Unix fd synchronously (use a GDBus call with a Unix fd list; in raw D-Bus, `h` is an index into the fd array). |

Properties: `version` u, `AvailableSourceTypes` u, `AvailableCursorModes` u.

**`org.freedesktop.portal.RemoteDesktop`**

| Method | Signature | Notes |
|---|---|---|
| `CreateSession` | `CreateSession(a{sv} options) -> (o handle)` | Use when requesting any device (combines with ScreenCast on the same session). |
| `SelectDevices` | `SelectDevices(o session_handle, a{sv} options) -> (o handle)` | Option key is `types` u (device mask). Response `Start` returns granted `devices` u. |
| `Start` | `Start(o session_handle, s parent_window, a{sv} options) -> (o handle)` | Response includes `devices` u, `clipboard_enabled` b (v2), `restore_token` s (v2), and the ScreenCast `Start` results (`streams`, etc.) when sources were selected. |
| `NotifyPointerMotion` | `NotifyPointerMotion(o session_handle, a{sv} options, d dx, d dy)` | Relative motion. |
| `NotifyPointerMotionAbsolute` | `NotifyPointerMotionAbsolute(o session_handle, a{sv} options, u stream, d x, d y)` | `stream` must be a node id from this session’s `streams`; `x,y` are in that stream’s logical coordinate space (origin top-left of stream). |
| `NotifyPointerButton` | `NotifyPointerButton(o session_handle, a{sv} options, i button, u state)` | `button`: Linux input code (272 left, 273 right, 274 middle). `state`: 0 released, 1 pressed. |
| `NotifyPointerAxis` | `NotifyPointerAxis(o session_handle, a{sv} options, d dx, d dy)` | Relative axis motion; options may include `finish` b. |
| `NotifyPointerAxisDiscrete` | `NotifyPointerAxisDiscrete(o session_handle, a{sv} options, u axis, i steps)` | `axis`: 0 vertical, 1 horizontal; `steps`: signed discrete steps. |
| `NotifyKeyboardKeycode` | `NotifyKeyboardKeycode(o session_handle, a{sv} options, i keycode, u state)` | `keycode` is a Linux **evdev** keycode (e.g. `KEY_ESC=1`, `KEY_A=30`); `state` 0/1. Supported by Mutter/KWin; some backends return `ENOTSUP` (e.g. xdp-wlr master). |
| `NotifyKeyboardKeysym` | `NotifyKeyboardKeysym(o session_handle, a{sv} options, i keysym, u state)` | XKB keysym (e.g. `XK_Escape=0xff1b`, `XK_a=0x61`, `XK_Return=0xff0d`). |
| `NotifyTouchDown` | `NotifyTouchDown(o session_handle, a{sv} options, u stream, u slot, d x, d y)` | Needs touchscreen device bit. |
| `NotifyTouchMotion` | `NotifyTouchMotion(o session_handle, a{sv} options, u stream, u slot, d x, d y)` | — |
| `NotifyTouchUp` | `NotifyTouchUp(o session_handle, a{sv} options, u slot)` | — |
| `ConnectToEIS` | `ConnectToEIS(o session_handle, a{sv} options) -> (h fd)` | RD v2. Returns EIS fd for libei sender; must be called after `Start`; once connected, **all** input must go through EIS; `Notify*` return errors. Once per session. |

Properties: `version` u, `AvailableDeviceTypes` u (`1` keyboard, `2` pointer, `4` touchscreen).

**`org.freedesktop.portal.Session`** (at the session handle path)

| Member | Signature | Notes |
|---|---|---|
| `Close` | `Close()` | Close session; releases portal-side resources. |
| `Closed` signal | `Closed(a{sv} details)` | Emitted on user revocation, portal shutdown, or session loss. Must stop capture/input immediately. |
| `version` property | `u` | — |

**`org.freedesktop.portal.Request`** (at the request handle path)

| Member | Signature | Notes |
|---|---|---|
| `Close` | `Close()` | Cancel a pending request (e.g. close a dialog). |
| `Response` signal | `Response(u response, a{sv} results)` | `response`: 0 success, 1 user cancelled, 2 interaction ended another way. |

**`org.freedesktop.portal.GlobalShortcuts`**

| Member | Signature | Notes |
|---|---|---|
| `CreateSession` | `CreateSession(a{sv} options) -> (o handle)` | Options `handle_token`, `session_handle_token`; result `session_handle` o. |
| `BindShortcuts` | `BindShortcuts(o session_handle, a(sa{sv}) shortcuts, s parent_window, a{sv} options) -> (o handle)` | Each shortcut: `(id, {description s, preferred_trigger s})`. Results: `shortcuts` a(sa{sv}) with `description` and `trigger_description`. Once per session. |
| `ListShortcuts` | `ListShortcuts(o session_handle, a{sv} options) -> (o handle)` | Results `shortcuts` a(sa{sv}). |
| `Activated` signal | `Activated(o session_handle, s shortcut_id, t timestamp, a{sv} options)` | Fired regardless of focus. |
| `Deactivated` signal | `Deactivated(o session_handle, s shortcut_id, t timestamp, a{sv} options)` | Key released; use with timestamps to debounce key repeat. |
| `ShortcutsChanged` signal | `ShortcutsChanged(o session_handle, a(sa{sv}) shortcuts, a{sv} options)` | Binding changed in system settings. |

`preferred_trigger` uses the XDG shortcuts trigger syntax: modifiers from `CTRL`, `ALT`, `SHIFT`,
`NUM`, `LOGO` plus an XKB keysym name without the `XKB_KEY_` prefix, joined with `+` (examples:
`a`, `CTRL+a`, `CTRL+ALT+Return`, `Escape`). It is advisory; the desktop may assign a different
combo and reports it in `trigger_description`.

**`org.freedesktop.portal.Screenshot`**

| Method | Signature | Notes |
|---|---|---|
| `Screenshot` | `Screenshot(s parent_window, a{sv} options) -> (o handle)` | Options: `handle_token`, `modal` b, `interactive` b. Response results: `uri` s (file URI of PNG). Not for continuous capture; may show a portal dialog/notification. |
| property | `version` u | — |

### 2.3 Option keys and types

| Interface / call | Key | Type | Values / notes |
|---|---|---|---|
| `CreateSession` | `handle_token` | `s` | Valid object-path element (must start with a letter); last component of Request path. |
| `CreateSession` | `session_handle_token` | `s` | Valid object-path element; last component of Session path. Prefix tokens (e.g. `bd_<uuid>`). |
| ScreenCast `SelectSources` | `types` | `u` | Bitmask: `1` MONITOR, `2` WINDOW, `4` VIRTUAL. Intersect with `AvailableSourceTypes`. |
| ScreenCast `SelectSources` | `multiple` | `b` | Request one stream only: `false`. |
| ScreenCast `SelectSources` | `cursor_mode` | `u` | `1` hidden, `2` embedded, `4` metadata. Option added in ScreenCast **v2**; check `AvailableCursorModes` (also v2) and pick a supported mode (`1` preferred, else `2`). |
| ScreenCast `SelectSources` | `restore_token` | `s` | ScreenCast **v4**; single-use token from a previous `Start`, only for screen-cast sessions. |
| ScreenCast `SelectSources` | `persist_mode` | `u` | ScreenCast **v4**: `0` none (default), `1` while app runs, `2` until revoked. |
| ScreenCast `Start` result | `streams` | `a(ua{sv})` | One tuple per stream: node id `u` + properties. |
| ScreenCast `Start` result | `restore_token` | `s` | ScreenCast **v4**. |
| Stream property | `position` | `(ii)` | Monitor streams only, compositor logical coordinates; optional. |
| Stream property | `size` | `(ii)` | Stream size in compositor logical coordinate space (may differ from pixel buffer size on HiDPI/transform). |
| Stream property | `source_type` | `u` | **v3**; expect `1` (MONITOR). |
| Stream property | `id` | `s` | **v4**; opaque, session-local, stable across restore; optional. |
| Stream property | `mapping_id` | `s` | **v5**; pairs a stream to a libei absolute-device region. |
| Stream property | `pipewire-serial` | `t` | **v6** (newer portals; not in 1.18.4/SC v5). Use as GStreamer/pipewire `target-object`. |
| RemoteDesktop `SelectDevices` | `types` | `u` | Device bitmask: `1` KEYBOARD, `2` POINTER, `4` TOUCHSCREEN. Intersect with `AvailableDeviceTypes`. |
| RemoteDesktop `SelectDevices` | `persist_mode` / `restore_token` | `u` / `s` | RemoteDesktop **v2**. |
| RemoteDesktop `Start` result | `devices` | `u` | Granted mask; intersect with requested mask. |
| RemoteDesktop `Start` result | `clipboard_enabled` | `b` | RD **v2**. |
| RemoteDesktop `Start` result | `restore_token` | `s` | RD **v2**. |
| `OpenPipeWireRemote` | — | — | No required options; pass `{}`. |

### 2.4 Version history (authoritative: runtime `version` property)

| Interface | Version | Additions |
|---|---|---|
| ScreenCast | v1 | Base: `CreateSession`, `SelectSources` (`types`, `multiple`), `Start`, `OpenPipeWireRemote`, `AvailableSourceTypes`. |
| ScreenCast | v2 | `cursor_mode` option + `AvailableCursorModes` property. |
| ScreenCast | v3 | Stream `source_type` property. |
| ScreenCast | v4 | Restore/persist session: `restore_token`/`persist_mode` in `SelectSources`, `restore_token` in `Start` results, stream `id`. |
| ScreenCast | v5 | Stream `mapping_id` (libei region pairing). |
| ScreenCast | v6 | Stream `pipewire-serial` (`t`); recent xdg-desktop-portal main (Ubuntu 24.04’s 1.18.4 reports v5, so expect `pipewire-serial` absent and target by node id). |
| RemoteDesktop | v1 | Base: session, `SelectDevices`, `Start`, `Notify*` methods. |
| RemoteDesktop | v2 | `restore_token`/`persist_mode`, `clipboard_enabled` result, `ConnectToEIS`. Some backends implement only a subset; probe capabilities and treat `ENOTSUP` as unsupported. |
| GlobalShortcuts | v1 | Initial interface. Backend availability: `xdg-desktop-portal-kde` 5.27+, `xdg-desktop-portal-gnome` 48+ (GNOME 46 does **not** have it), `xdg-desktop-portal-hyprland`; not in `xdp-wlr` 0.7/0.8. |
| Screenshot | v1/v2 | Base `Screenshot`; check `version` and introspect options. |

### 2.5 Request/Response handshake (exact rules)

1. Generate `handle_token` (and `session_handle_token` where supported). Both must be valid D-Bus
   object-path elements: `[A-Za-z0-9_]+`, **must start with a letter**. Use a letter prefix such as
   `bd_` + random hex (a bare UUID can start with a digit and produce an invalid path).
2. The portal places the Request at
   `/org/freedesktop/portal/desktop/request/<SENDER>/<handle_token>`
   where `<SENDER>` is the caller’s unique bus name (e.g. `:1.42`) with the leading `:` removed and
   `.` replaced by `_` (e.g. `1_42`). The Session path is
   `/org/freedesktop/portal/desktop/session/<SENDER>/<session_handle_token>`.
3. Subscribe to `org.freedesktop.portal.Request.Response` on the portal bus name for the predicted
   request path **before** making the call, with `NO_MATCH_RULE`/direct signal match (avoid missing
   a fast response). Call the method (e.g. `CreateSession`). The returned `o` is the actual request
   path; if it differs from the predicted path, unsubscribe and subscribe to the returned path.
4. Wait for `Response(response, results)`. `response == 0`: parse `results`; `1`: user cancelled;
   `2`: interaction ended otherwise. On cancel/error, close any created session (`Session.Close`)
   and release resources.
5. Request objects disappear after `Response`; do not rely on them afterwards. Use `Request.Close()`
   to cancel a pending dialog.
6. Errors can also be returned synchronously as D-Bus errors (e.g. `ENOTSUP`, permission denied,
   invalid token). Treat both sync errors and non-zero `Response` as failure; never continue with a
   partially created session.
7. Subscribe to `org.freedesktop.portal.Session.Closed` on the returned `session_handle` as soon as
   `CreateSession` succeeds. On `Closed`, mark the driver revoked, stop capture, release held inputs
   (best effort), emit a revocation event to the UI/model loop, and tear down the helper.
8. Timeouts: Start waits for a user dialog — allow up to ~180 s; `SelectDevices`/`SelectSources`/
   `CreateSession` ~15 s; `Notify*` ~3 s; `OpenPipeWireRemote` ~5 s; `Session.Close` ~1 s. Serialize
   input Notify calls through one queue.

### 2.6 Proven authorization sequence (from open-skydive behavior)

1. **Probe** (`Properties.GetAll` on `ScreenCast` and `RemoteDesktop`):
   `version`, `AvailableDeviceTypes`, `AvailableSourceTypes`, `AvailableCursorModes`; check
   PyGObject/Gio, D-Bus session bus, and GStreamer `pipewiresrc`/`videoconvert`/`appsink`.
2. **Choose masks**:
   - `device_mask = requested_devices & AvailableDeviceTypes` where requested is `POINTER (2)` only
     when a verified emergency stop exists; keyboard is never requested by default.
   - `source_mask = requested_sources & AvailableSourceTypes`, requested `MONITOR (1)`, fallback `1`.
   - If `device_mask` is non-zero, session interface is RemoteDesktop; otherwise ScreenCast.
3. **`CreateSession`** on that session interface with options
   `{session_handle_token: "bd_sess_<hex>", handle_token: "bd_req_<hex>"}`.
   Response 0 → `session_handle`. Subscribe `Session.Closed` immediately.
4. **If `device_mask`**: call `RemoteDesktop.SelectDevices(session_handle,
   {types: uint32(device_mask)})`; if `rd_version >= 2` and requested, add
   `persist_mode` (0/1/2) and `restore_token` (non-empty string). Wait for Response 0.
5. **ScreenCast `SelectSources`** on the same session:
   `{types: uint32(source_mask), multiple: false, cursor_mode: ...}`. Prefer `cursor_mode = 1`
   (hidden) if `AvailableCursorModes & 1`, else `2` (embedded) if available; omit if `sc_version < 2`.
6. **`Start`** on the session interface (RemoteDesktop if devices requested, else ScreenCast) with
   `(session_handle, parent_window="", {})`. `parent_window` may be empty for host apps; a
   Wayland parent uses `wayland:<handle>`, X11 uses `x11:<window-id>` (optional). Wait up to 180 s.
   Response 0 results:
   - `devices` = granted mask & requested mask;
   - `streams` = `a(ua{sv})` — require **exactly one** stream, `source_type == 1`,
     `width > 0 && height > 0`;
   - `restore_token` (if v2/v4).
7. **Parse stream**:
   `nodeId = u`; `position = (x,y)` only if present and len 2; `size = (w,h)`; `hasPosition`;
   `sourceType`; `mappingId`; `id`; `pipewire-serial` if present.
8. **`OpenPipeWireRemote`** (if GStreamer available): call with Unix fd list, get `fd`; target
   `target-object=<pipewire-serial>` when the `t` property exists, else `path=<nodeId>` (node id as
   decimal string). Create the grabber lazily on first capture.
9. **Fail closed** if capture cannot be tied to the selected monitor (no Electron fallback here:
   use `grim`/other capture fallback only if it can be matched by geometry, otherwise guide-only).
10. **Pointer/touch mapping**:
    - `NotifyPointerMotionAbsolute`: map target display-local coordinates to stream-local logical
      coordinates: `x = (pos.x - displayBounds.x) * stream.width / displayBounds.width`,
      `y = (pos.y - displayBounds.y) * stream.height / displayBounds.height`; reject out-of-bounds;
      pass `stream.nodeId` as `stream`. (`stream.width/height` here are the stream `size` property,
      i.e. logical coordinates, not necessarily the captured pixel dimensions.)
    - Buttons: `272` left, `273` right, `274` middle; track held buttons and release on close/revoke.
    - Scroll: `NotifyPointerAxisDiscrete` axis `0` vertical, `1` horizontal, steps =
      `sign(delta) * max(1, round(|delta|/90))` (reference behavior).
    - Keyboard (only if granted and explicitly opted in): `NotifyKeyboardKeysym` with XKB keysyms;
      track held keysyms and release on close.
11. **Mode gating** (reference behavior): `guide-only` unless emergency stop is verified **and**
    pointer was granted; then `pointer-only`. Keyboard injection is disabled because focus ownership
    cannot be confirmed on Wayland. `captureSource` is `portal-pipewire` only when PipeWire frames
    are proven available; otherwise fail closed or degrade to annotations-only.

### 2.7 Portal restrictions / pitfalls

- **Absolute motion requires a stream id** from this session’s `streams` list; there is no
  global-coordinate absolute motion call.
- **No global pointer position, button/key state, or foreground window** is exposed. Do not
  invent a pointer sample; report unknown. User-takeover detection via pointer/keys is impossible
  through the portal alone.
- **Keyboard focus limits**: synthetic keys go to whatever the compositor considers focused. The
  portal cannot verify focus; global shortcuts/secure dialogs may ignore synthetic input. Never
  type passwords or assume focus.
- **Screen selection is user-mediated**: the portal dialog selects the monitor; stream `position`
  can be missing on some backends. `id`/`mapping_id` are opaque, not compositor output names or
  indices.
- **Permissions are session-scoped**; user can revoke at any time (`Session.Closed`). Restore
  tokens are single-use and require persist modes; store outside the repo/secrets.
- **OpenPipeWireRemote is not a Request**; return fd must be taken from the fd list and ownership
  transferred/closed cleanly.
- **Serialization**: D-Bus calls and PipeWire capture should be serialized or guarded; release all
  held buttons/keysyms before `Session.Close`.
- **EIS exclusivity**: after `ConnectToEIS`, `Notify*` methods error. Use one path only.
- `xdp-wlr` 0.7.1/0.8 implements only ScreenCast + Screenshot (plus newer master RemoteDesktop via
  wlroots virtual input); inspect `org.freedesktop.portal.RemoteDesktop` presence/version before
  planning portal input on wlroots.

---

## 3. PipeWire frame capture from the portal stream

### 3.1 Options

| Option | How | Notes / dependencies |
|---|---|---|
| GStreamer `pipewiresrc` via PyGObject | Parse-launch pipeline with `appsink`, pull samples with `emit("try-pull-sample", timeout_ns)`, map buffer, copy bytes | Used by open-skydive. Deps: `python3-gi`, `gir1.2-gstreamer-1.0`, `gstreamer1.0-pipewire`, `gstreamer1.0-plugins-base` (`videoconvert`, `appsink`). PNG encoding additionally needs `pngenc` (`gstreamer1.0-plugins-good`) or GdkPixbuf (`gir1.2-gdkpixbuf-2.0`). |
| GStreamer CLI (`gst-launch-1.0`) | Run a pipeline writing PNG/raw frames to a file/fd, or `pngenc ! multifilesink` | Simple, but process/fd passing of the portal fd (`fd=N` with inherited fd) and per-frame latency/cleanup are clumsier; still viable for a prototype helper. |
| libpipewire directly (C) | `pw_context_new`, `pw_context_connect_fd(fd, ...)`, `pw_stream_new`, connect with `PW_KEY_TARGET_OBJECT=<serial>`/node id, handle `PW_STREAM_FLAG_AUTOCONNECT`, map MemFd/DmaBuf buffers in `process` callback | Smallest latency/deps (`libpipewire-0.3-dev`), but must handle SPA buffer data types (MemFd vs DmaBuf), formats, and renegotiation. More code than GStreamer. |
| ffmpeg | **No standard PipeWire ScreenCast input** in ffmpeg; use only X11 `x11grab` or DRM `kmsgrab` (root) as fallback | Do not rely on ffmpeg for portal PipeWire streams. |

### 3.2 Reference pipeline and behavior

Open-skydive’s helper uses this GStreamer launch description against the portal fd:

```
pipewiresrc fd=<pw_fd> target-object=<pipewire-serial>|path=<node_id>
  do-timestamp=true keepalive-time=1000
  ! videoconvert ! video/x-raw,format=BGRA
  ! appsink name=sink emit-signals=false max-buffers=1 drop=true sync=false
```

Behavior details worth reimplementing:

- Target selection: when the stream property `pipewire-serial` (u64, ScreenCast v6) exists, use
  `target-object=<serial>`; otherwise use `path=<node_id>`. Older GStreamer builds may only support
  `path`; tolerate failure and fall back.
- `max-buffers=1 drop=true sync=false` keeps only the newest frame; discard a stale queued frame
  before each grab with a zero-timeout pull so an overlay hide/uncapture doesn’t return an old
  frame.
- Pull with `timeout_ms` (reference: 4000 ms; clamp min 500 ms). Read caps `width/height`; require
  > 0. Map buffer read-only.
- Frame size may include row stride padding: expected `width*height*4` BGRA bytes. If
  `len(raw) > expected`, compute `stride = len(raw) // height` and repack `width*4` bytes per row.
- Output in reference is base64 **BGRA raw** with `width`, `height`, `format: "bgra"`,
  `nodeId`, `dataBase64` in a JSON line. Verify returned `nodeId == stream.nodeId` and aspect ratio
  matches the authorized stream; reject mismatches.
- Draining stderr of the helper is mandatory (GStreamer/GLib warnings can fill a 64 KiB pipe and
  deadlock).
- Capture is lazy: create the pipeline on first capture, not at authorization; close pipeline
  (`set_state(NULL)`) and close the portal fd on helper close/revocation.

### 3.3 Proposed blood-drive helper (JSON-line, PNG frames)

A single Python helper (e.g. `helpers/bd-wayland-portal.py`) speaking newline-delimited JSON over
stdin/stdout, spawning with a minimal environment (PATH, HOME, XDG_RUNTIME_DIR,
DBUS_SESSION_BUS_ADDRESS, WAYLAND_DISPLAY, XDG_CURRENT_DESKTOP, XDG_SESSION_TYPE, LANG; never API
keys). Operations mirror the proven model:

| Request `op` | Params | Response `result` |
|---|---|---|
| `probe` | — | `{python, pygobject, dbus, portal, remoteDesktop, screenCast, pipewireCapture, remoteDesktopVersion, screenCastVersion, availableDeviceTypes, availableSourceTypes, availableCursorModes, missing[], errors{}}` (also supports `--probe` one-shot stdout JSON) |
| `authorize` | `devices`, `sourceTypes`, `cursorMode`, `parentWindow`, optional `persistMode`, `restoreToken` | `{sessionHandle, portal{...}, devices, streams[{nodeId,x,y,width,height,hasPosition,sourceType,mappingId,id}], restoreToken, pipewireCaptureAvailable, capabilities{...}}` |
| `capture` | `timeoutMs` | `{width, height, format: "png", nodeId, dataBase64}` (PNG) or raw BGRA if PNG encoder unavailable |
| `pointer_motion_absolute` | `stream`, `x`, `y` | `{ok: true}` |
| `pointer_button` | `button`, `down` | `{ok: true}` |
| `pointer_axis` | `dx`, `dy` (steps) | `{ok: true}` |
| `keyboard_keysym` | `keysym`, `down` | `{ok: true}` (only if keyboard granted and explicitly enabled) |
| `close` | — | releases held buttons/keysyms, closes pipeline/fd, `Session.Close()`; `{closed: true}` |

Events are pushed as `{"type":"event","event":"revoked","reason":"portal_session_closed",...}` when
`Session.Closed` fires or helper/transport dies. Errors: `{"id":N,"ok":false,"code":"user_denied|
revoked|timeout|capture_unavailable|permission_denied|unsupported|...","message":"..."}`.

PNG encoding for the helper: two easy paths:

- GStreamer: `pipewiresrc ... ! videoconvert ! pngenc ! appsink` (gives PNG buffers directly), or
  keep the proven BGRA pipeline and encode each frame with GdkPixbuf
  (`GdkPixbuf.Pixbuf.new_from_bytes`/`new_from_data` then `save_to_bufferv("png", [], [])`).
- If neither PNG encoder is present, return raw BGRA (`format: "bgra"`) and let the caller encode;
  at 1080p BGRA base64 is ~11 MB/line, so PNG is strongly preferred for stdio transport.

Constraints for the parent (Blood) side: read arbitrarily long lines (not line-buffer-limited),
drain helper stderr, apply per-op timeouts, and kill the helper (then `Session.Close`) on parent
shutdown; helper `SIGTERM`/`SIGINT` should `_exit` or close cleanly (closing fds lets portal tear down
the session and releases the PipeWire node).

Dependencies for this helper: `python3`, `python3-gi`, `gir1.2-gstreamer-1.0`,
`gstreamer1.0-pipewire`, `gstreamer1.0-plugins-base` (`videoconvert`, `appsink`), optionally
`gstreamer1.0-plugins-good` (`pngenc`) or `gir1.2-gdkpixbuf-2.0`. Runtime also needs a running
desktop portal backend and PipeWire session.

---

## 4. Input fallbacks

### 4.1 `/dev/uinput` (via a small C helper)

Works under every compositor/X11 because it creates a kernel input device that libinput/udev picks
up like real hardware. Requires read/write access to `/dev/uinput` (typically root-only by default).

Device creation sequence:

1. `fd = open("/dev/uinput", O_WRONLY | O_NONBLOCK | O_CLOEXEC)`.
2. `ioctl(fd, UI_SET_EVBIT, EV_KEY)`; `UI_SET_EVBIT` for `EV_REL` (relative pointer), and/or
   `EV_ABS` (absolute pointer); `EV_SYN` is implicit.
3. Enable codes:
   - pointer buttons: `UI_SET_KEYBIT` for `BTN_LEFT(272)`, `BTN_RIGHT(273)`, `BTN_MIDDLE(274)`,
     optional `BTN_SIDE(275)`, `BTN_EXTRA(276)`;
   - keyboard: `UI_SET_KEYBIT` for every `KEY_*` you may send (e.g. `KEY_ESC=1`, `KEY_A=30`,
     `KEY_LEFTCTRL=29`, `KEY_LEFTSHIFT=42`, `KEY_ENTER=28`, `KEY_TAB=15`);
   - relative pointer: `UI_SET_RELBIT` for `REL_X`, `REL_Y`, `REL_WHEEL`, `REL_HWHEEL`;
   - absolute pointer: `UI_SET_ABSBIT` for `ABS_X`, `ABS_Y`; set ranges with `UI_ABS_SETUP`
     (`struct uinput_abs_setup {code, absinfo{value, minimum, maximum, fuzz, flat, resolution}}`,
     e.g. `0..32767` or screen pixel bounds); set `UI_SET_PROPBIT` for `INPUT_PROP_DIRECT`
     (tablet/touchscreen-style device mapping the full desktop) or use a relative mouse + known
     position (not available on Wayland). Absolute device mapping across multiple monitors is
     compositor/libinput-dependent; test per compositor.
4. Optionally `UI_DEV_SETUP` with `struct uinput_setup {name, id{bustype,vendor,product,version}}`
   (`BUS_USB`, vendor/product e.g. `0x1234`), then `UI_DEV_CREATE`; legacy path: write
   `struct uinput_user_dev` then `UI_DEV_CREATE`.
5. Write `struct input_event` records (`timeval` 16 bytes on 64-bit + `__u16 type` + `__u16 code` +
   `__s32 value` = 24 bytes) and terminate each batch with `EV_SYN`/`SYN_REPORT` (value 0). For
   relative motion: `EV_REL` `REL_X`/`REL_Y`; absolute: `EV_ABS` `ABS_X`/`ABS_Y`; buttons:
   `EV_KEY` `BTN_LEFT` value 1/0; wheel: `EV_REL` `REL_WHEEL` ±1/±120 depending on kernel
   convention (`REL_WHEEL` value 1 per detent). Sleep briefly after `UI_DEV_CREATE` so udev/libinput
   can discover the device (persistent device via a daemon avoids races).
6. On exit, `UI_DEV_DESTROY` and close fd; kernel releases pressed keys/buttons automatically when
   the device disappears. Release held keys/buttons explicitly before destroying to avoid stuck
   state in some compositors.

Permissions / udev: default `/dev/uinput` is `crw------- root root` (observed on current host:
`crw------- 1 root root 10, 223`). A udev rule such as
`KERNEL=="uinput", SUBSYSTEM=="misc", MODE="0660", GROUP="input", TAG+="uaccess"` plus
`modprobe uinput` grants the active local session user access via logind/`uaccess`; alternatively a
dedicated group and user membership. Do not make it world-writable: any user with uinput access can
inject input. Loading the rule requires root and `udevadm control --reload && udevadm trigger`
(do not perform on a shared host without consent).

Caveats: no per-window targeting; keyboard events go to the focused surface; absolute coordinates
depend on libinput device classification and monitor layout; no readback of physical pointer;
compositors may show “virtual input” indicators or apply accessibility policies.

### 4.2 CLI tools

| Tool | Mechanism | Typical commands | Requirements / caveats |
|---|---|---|---|
| `ydotool` | Daemon `ydotoold` holds a `/dev/uinput` device; client talks over Unix socket (default `/run/user/$UID/.ydotool_socket`, `YDOTOOL_SOCKET`) | Ubuntu 24.04 has **0.1.8**: `ydotool mousemove 100 100`, `ydotool mousemove_relative -- -100 100`, `ydotool click 1|2|4|5`, `ydotool key ctrl+alt+f1`, `ydotool type 'text'`. v1.0+ syntax differs: `ydotool mousemove --absolute -x 100 -y 100`, `click 0xC0`, `key <evdev>:1 <evdev>:0`. Probe `ydotool --help`. | Needs `ydotoold` running with `/dev/uinput` access (usually root or udev rule); device recognition delay if no daemon; screen coords absolute only via uinput mapping caveats. Not installed on current host. |
| `wtype` | `zwp_virtual_keyboard_manager_v1` (wlroots-style virtual keyboard) | `wtype "text"`, `wtype -M ctrl c -m ctrl`, `wtype -P left -p left`, `wtype -d 20 "foo"` | Works on wlroots compositors (Sway/river/Hyprland); does not work on GNOME/KDE native Wayland (protocol not exposed). Releases pressed keys on exit. No pointer control. |
| `dotool` | Reads a command language on stdin, writes `/dev/uinput` (system-wide, supports layouts) | stdin actions (see `dotool(1)`); e.g. `dotool` used by Numen | Needs `/dev/uinput` + udev rule; not packaged on Ubuntu 24.04 (`apt-cache policy dotool` n/a). |
| `wlrctl` | wlroots virtual keyboard/pointer + foreign-toplevel + output management | `wlrctl pointer move <dx> <dy>`, `wlrctl pointer click [left|right|middle]`, `wlrctl pointer scroll <dy> <dx>`, `wlrctl keyboard type <string> [modifiers]` | **No absolute pointer move** and no individual key press in 0.2.2; relative pointer only. Requires wlroots protocols; not GNOME/KDE. Good for headless tests. |
| `xdotool` / XTest | X11 XTest extension (`libXtst`: `XTestFakeMotionEvent`, `XTestFakeRelativeMotionEvent`, `XTestFakeButtonEvent`, `XTestFakeKeyEvent`) | `xdotool mousemove x y`, `click 1`, `key ctrl+a`, `type text`, `getmouselocation --shell`, `search --name ...` | X11 native only for full control; on Wayland sets `DISPLAY` to XWayland and only reaches XWayland windows; cannot move native Wayland pointer/reach native focus. XGrabKey fails for native focus. |
| `xdotool` wheel | XTest buttons 4 (up)/5 (down), 6/7 horizontal | `xdotool click 4` etc. | Same X11/XWayland limits. |

### 4.3 wlroots virtual pointer + virtual keyboard protocols

Protocols (not in wayland-protocols; XML from wlroots/wlr-protocols, MIT):

- `zwlr_virtual_pointer_manager_v1` (`wlr-virtual-pointer-unstable-v1.xml`):
  `create_virtual_pointer(wl_seat seat)` → `zwlr_virtual_pointer_v1`.
  Requests: `motion_absolute(u time, u x, u y, u x_extent, u y_extent)`,
  `motion(u time, u dx, u dy)`, `button(u time, u button, u state)`,
  `axis(u time, u axis, d value)`, `axis_discrete(u time, u axis, d value, i discrete)`,
  `axis_source(u source)`, `frame()`.
  `x,y` are in the virtual screen of `x_extent × y_extent` (use the full output-layout bounding box;
  account for negative layout offsets by normalizing with min x/y). Timestamps are milliseconds
  (monotonic, `0` is accepted by many compositors); call `frame()` after a batch when supported.
- `zwp_virtual_keyboard_manager_v1` (`virtual-keyboard-unstable-v1.xml`):
  `create_virtual_keyboard(wl_seat)` → `zwp_virtual_keyboard_v1`;
  `keymap(u format, h fd, u size)` with `format=1` (XKB keymap text, e.g.
  `xkb_keymap_new_from_names(..., NULL, 0)` serialized via `xkb_keymap_get_as_string`), passed as a
  memfd/temp file fd; `key(u time, u key, u state)` where `key` is the **XKB keycode = evdev
  keycode + 8** (e.g. Esc evdev 1 → 9); `modifiers(u depressed, u latched, u locked, u group)`.
- Caveats: compositors differ in whether they advertise these to arbitrary clients (wlroots
  Sway/river yes; Hyprland keyboard yes, pointer where advertised; GNOME/KDE no). Protocols have no
  session/permission model: any client with the Wayland socket can inject. No readback or
  confirmation of focus. Relative `wlrctl pointer move` is unusable for absolute targeting without
  pointer position; use `motion_absolute` with layout geometry (`swaymsg -t get_outputs -r`).

### 4.4 libei / EIS via portal `ConnectToEIS`

- Available to unprivileged apps **through the portal** (RemoteDesktop v2 `ConnectToEIS` returns an
  EIS fd). Call after `Start`, hand the fd to libei (`ei_setup_backend_fd`) — the portal/libei
  handshake then yields devices/regions (absolute pointer regions matched to stream `mapping_id`
  from ScreenCast v5).
- Once connected, all input must use libei; portal `Notify*` methods error. Once per session.
- Backend support varies: recent xdp-kde master (EIS support) and newer mutter/xdp-gnome; Ubuntu
  24.04’s xdp-kde 5.27.11 has no EIS backend, and GNOME 46 backend support must be probed. Treat as
  an experimental/optional strategy and fall back to `Notify*` or other input paths.
- Direct EIS sockets outside the portal are compositor-specific and not a portable unprivileged
  interface. `libei-dev`/`libeis-dev` 1.2.1 are available in Ubuntu 24.04 apt if a C helper is
  added.

---

## 5. Overlay annotations

### 5.1 Wayland: `zwlr_layer_shell_v1` overlay

Protocol: `wlr-layer-shell-unstable-v1.xml` (wlroots/wlr-protocols, MIT; **not** in
wayland-protocols). Supported by KWin (confirmed `layershell_v1.cpp` in KWin), Sway, river,
Hyprland, Wayfire; **not** by GNOME/Mutter.

Minimal client flow:

1. `wl_display_connect(WAYLAND_DISPLAY)`; bind `wl_compositor`, `wl_shm`, `wl_output` (or pass
   output NULL for default output), and `zwlr_layer_shell_v1`.
2. `wl_compositor.create_surface()` → `wl_surface`.
3. `zwlr_layer_shell_v1.get_layer_surface(surface, output, layer, namespace)` with
   `layer = 3` (`overlay`; enum: 0 background, 1 bottom, 2 top, 3 overlay) and a namespace such as
   `"bd-overlay"`.
4. Configure geometry: `set_size(width, height)` (e.g. full output size, or 0 for compositor
   default), `set_anchor(top|bottom|left|right)` (`1|2|4|8`) to span the target output,
   `set_exclusive_zone(-1)` (do not reserve space), `set_keyboard_interactivity(0)` (none),
   optional `set_margin(...)`.
5. **Click-through**: create an empty `wl_region` via `wl_compositor.create_region()` and call
   `wl_surface.set_input_region(empty_region)` (also set the layer surface’s input region if the
   protocol version exposes it; empty region = all input passes through). Set an empty opaque
   region (`wl_surface.set_opaque_region(NULL or empty)`) so the buffer is treated as transparent.
6. `wl_surface.commit()`; wait for `zwlr_layer_surface_v1.configure(serial, width, height)`; then
   `ack_configure(serial)` and attach an `ARGB8888` buffer (premultiplied alpha) from `wl_shm`
   (memfd + mmap, double-buffered; or EGL); damage and commit. Redraw on input/command; destroy on
   clear/quit. Handle `wl_output` scale/transform if drawing in physical pixels; otherwise use
   logical size from configure and scale drawing commands.
7. If `zwlr_layer_shell_v1` is absent (GNOME), exit with a distinct status (e.g. `2`) so the
   backend can fall back; do not silently create a normal window.

### 5.2 X11 overlay

Implemented as `helpers/bd-x11-overlay.c` (built with `sh helpers/build-x11-overlay.sh`); see
[`OVERLAYS.md`](OVERLAYS.md) for the protocol, env vars and verification status.

- Creates one borderless override-redirect (`override_redirect=True`) window per X screen covering
  the root, sets `_NET_WM_WINDOW_TYPE_OVERLAY` / `_NET_WM_BYPASS_COMPOSITOR`, maps/raises it, and
  draws with Cairo. With a compositing manager (`_NET_WM_CM_<screen>`) and a 32-bit ARGB visual it
  uses a transparent ARGB window (XRender).
- Click-through in both modes:
  `XShapeCombineRectangles(dpy, win, ShapeInput, 0, 0, NULL, 0, ShapeSet, Unsorted)` (zero rects).
- Without a compositor, ARGB transparency degrades (black/opaque). The daemon then falls back to an
  opaque window whose `ShapeBounding` mask is derived from the Cairo alpha render, so only
  annotation pixels are visible and the rest of the desktop shows through. XWayland
  override-redirect windows still have stacking/focus limitations and do not reliably cover native
  Wayland windows on GNOME; X11 input remains xdotool/XTEST.

### 5.3 GNOME fallback and recommended helper

- GNOME has no layer-shell, cannot position/raise arbitrary native Wayland windows, and has no
  standard always-on-top API. Do not promise live overlay on GNOME: fall back to
  **annotating the captured frame** (compositing marks/arrows on a copy of the screenshot returned
  to the model/UI, or a normal toplevel window the user opens) and mark overlay capability false.
  A GNOME Shell extension is out of scope for a small helper.
- Current implementation and protocol: see [`OVERLAYS.md`](OVERLAYS.md)
  (persistent Wayland layer-shell daemon `helpers/bd-overlay.c`, persistent X11 daemon
  `helpers/bd-x11-overlay.c`, text annotations/TTL, emergency stop).
- Reference implementation notes: a C helper per display server sharing the same protocol:
  - **Wayland libs**: `libwayland-client`, `libcairo` (draw), `wayland-scanner`; `pkg-config --cflags
    --libs wayland-client cairo`. Generate `wlr-layer-shell-unstable-v1-client-protocol.h` and
    `-protocol.c` from the XML (`wayland-scanner client-header` / `private-code`), link them into
    the helper. For X11: `libX11`, `libXext` (Shape), `libXrender`/`cairo-xlib` (optional) —
    `pkg-config --cflags --libs x11 xext cairo`.
  - **Protocol XML**: copy `wlr-layer-shell-unstable-v1.xml` from wlroots/wlr-protocols into
    `helpers/protocols/` (Ubuntu 24.04 has no `wlr-protocols` package; `libwlroots-dev` 0.17.1 is
    available but not needed for raw clients). `wayland-protocols` package provides `xdg-shell`,
    `xdg-output`, etc. if needed.
  - **Build**: Wayland `sh helpers/build-overlay.sh` (`wayland-scanner`, `libwayland-dev`,
    `wayland-protocols`, `libcairo2-dev`); X11 `sh helpers/build-x11-overlay.sh`
    (`libx11-dev`, `libxext-dev`, `libxrender-dev`, `libcairo2-dev`). No wlroots/EGL dependency
    required for software ARGB `wl_shm` drawing.
  - **Helper interface**: JSON lines on stdin/stdout (`{"op":"begin","output":...,"width":...,"height":...}`,
    `{"op":"clear"}`, `{"op":"draw","ops":[...]}` with marks/arrows/pointer, `{"op":"close"}`);
    stdout emits `{"ok":true}` / `{"error":"unsupported"}` and exit code 2 on no layer-shell. Keep
    the buffer double-buffered at output size; input region empty for the whole lifetime.
  - A Python/GTK helper is a poor fit: GTK4 cannot select layer-shell without the external
    `gtk4-layer-shell` library (not packaged in Ubuntu 24.04), and GTK3 has no layer-shell support.
    A Python ctypes Wayland client is possible but much more brittle than small C. Choose C.

---

## 6. Capture fallbacks and geometry

### 6.1 Capture fallback commands

| Method | Command (examples) | Works on | Notes |
|---|---|---|---|
| Portal ScreenCast + PipeWire | helper `authorize` + `capture` | GNOME, KDE, Sway/river via xdp-wlr, Hyprland via xdp-hyprland | Continuous, permissioned, gives stream `position`/`size`; primary path. |
| `grim` | `grim -o "<output>" /tmp/frame.png` or `grim -g "x,y WxH" -` (PNG to stdout) | wlroots (Sway/river/Hyprland) | `wlr-screencopy`; fast; single frame; fast enough for ~10–30 fps at modest sizes but no permission session; output names from `swaymsg -t get_outputs`. |
| `gnome-screenshot` | `gnome-screenshot -f /tmp/frame.png` | GNOME (X11 and Wayland) | Whole screen/interactive; no per-monitor selection reliably; flashes/notifications; not high-frequency. |
| `spectacle` | `spectacle -b -n -o /tmp/frame.png` | KDE Plasma | `-b` background, `-n` no notify, `-o` output; region/window flags available (`-r`, `-a`). |
| ImageMagick `import` | `import -display :0 -window root /tmp/frame.png` | X11 | XGetImage/XShm; needs `imagemagick`; not Wayland-native. |
| `ffmpeg -f x11grab` | `ffmpeg -f x11grab -video_size 1920x1080 -i :0.0+0,0 -frames:v 1 -y /tmp/frame.png` (or `-f image2pipe -vcodec png -`) | X11 / XWayland | Screen region capture; XWayland only sees XWayland composites? On Wayland, XWayland root capture generally does not include native Wayland windows; use only pure X11. |
| Portal `Screenshot` | D-Bus `org.freedesktop.portal.Screenshot.Screenshot` | GNOME/KDE/xdp-wlr/xdp-gtk | Response `uri` points to a PNG file; may prompt/notify; use for one-shot, not streaming. |

### 6.2 Display geometry per compositor

| Compositor | Command / API | Fields / notes |
|---|---|---|
| Sway | `swaymsg -t get_outputs -r` | JSON per output: `name`, `active`, `rect{x,y,width,height}`, `scale`, `transform`. Layout coordinates for portal/absolute mapping. |
| Hyprland | `hyprctl monitors -j` | `id`, `name`, `x`, `y`, `width`, `height`, `scale`, `transform`, `focused`. |
| wlroots generic | `wlr-randr --json` (if installed) or `wayland-info`/`swaymsg` | Output names/modes/positions; `wayland-info` also lists protocols (check layer-shell/virtual pointer presence). |
| KDE / KWin | `kscreen-doctor -o` (human-readable geometry; newer KScreen supports `-j`), KWin scripting/`kdotool` for windows | Parse output geometry/scale/rotation from mode lines. KWin D-Bus scripting (`org.kde.KWin` / KWin scripting) can enumerate windows; `kdotool` if installed. |
| GNOME / Mutter | D-Bus `org.gnome.Mutter.DisplayConfig.GetCurrentState` on `/org/gnome/Mutter/DisplayConfig` (`gdbus call --session --dest org.gnome.Mutter.DisplayConfig --object-path /org/gnome/Mutter/DisplayConfig --method org.gnome.Mutter.DisplayConfig.GetCurrentState`) | Returns serial, physical monitor modes, logical monitors `(x, y, scale, transform, primary, ...)`, properties. Prefer portal stream `position`/`size` when available. |
| X11 | `xdpyinfo | grep dimensions`; `xrandr --listmonitors` (e.g. `0: +*HDMI-1 1920/509x1080/286+0+0 HDMI-1`); `xrandr --current` | Root coordinates in pixels; multi-monitor `xrandr` geometry. XWayland `xrandr` sees XWayland/RandR mirrored layout, not authoritative for native Wayland outputs. |

### 6.3 Multi-monitor mapping and normalized coordinates

Let the authorized portal stream have logical size `(sw, sh)` and optional compositor-space position
`(sx, sy)` (from stream properties `size`, `position`). Let the captured frame have pixel size
`(fw, fh)`. A model-specified coordinate can be normalized `(u, v)` or pixels `(fx, fy)` in the
frame.

- **Frame → stream logical** (for portal `NotifyPointerMotionAbsolute` and display-local overlay):
  `u = fx / fw`, `v = fy / fh`; `x_stream = u * sw`, `y_stream = v * sh`. Pass `stream` node id.
  Reject points outside `[0, sw) × [0, sh)`.
- **Frame → compositor/global logical**: `gx = sx + u * sw`, `gy = sy + v * sh`. This is only valid
  when the stream’s monitor identity is known (or it is the only monitor).
- **Display bounds → frame pixels** (opposite direction, e.g. model coordinates from a display
  region): `fx = (x_global - sx) / sw * fw`, `fy = (y_global - sy) / sh * fh`; `scale_x = fw / sw`,
  `scale_y = fh / sh` (HiDPI/fractional scaling/rotation may make `fw != sw * integer`; always use
  measured `fw,fh` and `sw,sh`).
- **Portal stream ↔ monitor matching (fail closed)**:
  - `source_type` must be MONITOR (`1`).
  - Require positive `size`; if `position` is absent and more than one monitor exists, refuse
    (cannot uniquely map).
  - Match against enumerated monitors by aspect ratio tolerance `abs((stream_w/stream_h) /
    (bounds_w/bounds_h) - 1) < 0.01` **and** exact `position == bounds.xy` (when present), requiring
    **exactly one** match. Never use stream `id`/`mapping_id` as a monitor index or name (opaque).
  - Reject if the expected/selected display id doesn’t match; never silently fall back to primary.
- **X11**: `XTestFakeMotionEvent(display, screen, gx, gy, 0)` takes root pixel coordinates; monitor
  layout from `xrandr`. Convert normalized model coords via the target monitor’s rect.
- **`/dev/uinput` absolute**: map `(gx, gy)` into the layout bounding box `(min_x, min_y, layout_w,
  layout_h)` (`min_x = min(rect.x)`, etc.) to device ABS range `[0, max]`:
  `abs_x = round((gx - min_x) / layout_w * ABS_MAX)`, `abs_y = round((gy - min_y) / layout_h *
  ABS_MAX)`. Verify on the target compositor; libinput may map absolute devices to the whole
  desktop or active output.
- **Normalized model coordinates**: use `0..1` or `0..1000` consistently in the Blood backend and
  convert once at the capture-frame boundary; all input paths above derive from frame pixels or
  normalized coords, never mixing compositor logical units with frame pixels.

---

## 7. Safety mechanisms (emergency stop and user takeover)

### 7.1 Why global key grabs fail on native Wayland

- Wayland’s core model gives keyboard focus and key events only to the compositor and the focused
  client; there is no X11-style `XGrabKey` over the whole session.
- `XGrabKey`/`XGrabKeyboard` via Xlib only reach XWayland: they succeed (`BadAccess` aside) but
  receive nothing while a native Wayland window has focus. `XGrabKey` must therefore **not** be
  treated as verified on a Wayland session (open-skydive explicitly requires an opt-in verified
  signal before trusting a registered Electron global shortcut on Wayland).
- Wayland has no global input monitor/readback either: no pointer position, no key state, no
  “any user input” event without portal `InputCapture` (separate portal with its own permission and
  screen-sharing semantics), libinput/evdev access (requires `/dev/input` permissions), or
  compositor-specific IPC.

### 7.2 Emergency-stop options (in order of portability)

1. **GlobalShortcuts portal** (GNOME 48+, KDE 5.27+, xdp-hyprland; probe interface presence):
   - `CreateSession` → `BindShortcuts` with one or more shortcuts such as
     `("bd_emergency_stop", {description: "Stop blood-drive", preferred_trigger: "Escape"})` or a
     chord like `"CTRL+ALT+Escape"` (advisory; user may change it).
   - Listen to `Activated(session_handle, shortcut_id, timestamp, options)` and
     `Deactivated(...)` signals on `org.freedesktop.portal.GlobalShortcuts`.
   - **Esc-twice semantics**: count `Activated` events for the stop shortcut; require two
     activations within a short window (e.g. 800–1000 ms), ignoring key-repeat duplicates
     (`Deactivated` + timestamp, or ignore repeats with same timestamp/held state). First Esc arms
     the stop, second stops and releases all held inputs; any other action/timeout disarms. Do not
     register bare `Escape` if it would hijack normal Esc system-wide — prefer a chord, or make
     the binding user-visible and configurable. `Escape` is only safe as an emergency stop if the
     user explicitly binds it and expects global capture.
   - Bind is once per session; handle `ShortcutsChanged`; if the portal lacks GlobalShortcuts
     (GNOME 46), fall through.
2. **Compositor IPC bindings**:
   - **Sway**: user config `bindsym --no-warn <combo> exec <blood-drive-stop-helper>` (or write a
     config drop-in and reload); `swaymsg -t subscribe -m '["binding"]'` emits binding events for
     configured binds, or the helper can connect back to the daemon via a Unix socket. `swaymsg`
     can run commands; runtime `bindsym` support depends on sway version/config — validate by
     querying `swaymsg -t get_binding_state` / reading config. Do not rewrite the user’s config
     silently; document/install with consent.
   - **Hyprland**: `hyprctl` / config `bind = SUPER, ESCAPE, exec, ...`; `hyprctl reload`;
     Hyprland IPC event socket `$XDG_RUNTIME_DIR/hypr/$HYPRLAND_INSTANCE_SIGNATURE/.socket2.sock`
     for workspace/active events; for stop, a configured bind invoking a stop helper is simplest.
     Prefer GlobalShortcuts portal when available (`xdp-hyprland`).
   - **river**: `riverctl map normal <mods> <key> spawn ...`; no portal GlobalShortcuts.
   - **GNOME 46**: no compositor bind CLI without shell extension; cannot guarantee a global stop.
     Therefore Wayland GNOME 46 without a verified stop must run in **guide-only** mode (capture +
     annotations, no input).
3. **X11 native**: `XGrabKey` on the root window with `GrabModeAsync`/`OwnerGrabButton`, catch
   `BadAccess` if the combo is taken, select `KeyPress`/`KeyRelease` on root; works across X11 apps.
   On XWayland inside Wayland, treat as unverified (only sees XWayland focus).
4. **Evdev/input-group monitoring** (`/dev/input/event*` requires `input` group or root): read
   physical keyboard EV_KEY events for Esc while also using it for user-takeover detection; not
   available by default, and Wayland compositors may grab devices exclusively (`EVIOCGRAB`).
   Document as optional privileged enhancement, not assumed.
5. **Portal `InputCapture`** (where supported): separate permission to capture input events; heavy
   and not needed for first version; could support user-takeover detection on GNOME/KDE later.

### 7.3 User takeover, held state, and fail-closed rules

- **No pointer/key sampling on Wayland**: report `pointerSample: false`, `keyState: false`,
  `focusTracking: false`, `windowActivation: false`, `takeoverDetection: false` unless an
  explicitly verified mechanism (evdev/InputCapture) exists. Do not synthesize pointer positions.
- **Focus**: portal keyboard events go to the compositor’s focused surface; there is no way to
  confirm the target is the intended window. Default to **pointer-only** on Wayland; keyboard
  injection remains disabled unless an explicit user opt-in/acceptance of that risk exists, and
  never type secrets/passwords.
- **Capabilities gating**: if capture is available but emergency stop is not verified or pointer
  isn’t granted → `guide-only` (annotations/capture only, refuse all input). If pointer + stop are
  verified → `pointer-only`. Never assume X11 parity.
- **Held inputs release**: track pressed buttons and keysyms/keys; release them on Close, on
  `Session.Closed`, on helper error/EOF, and on parent death. With portal, call
  `NotifyPointerButton(..., 0)` / `NotifyKeyboardKeysym(..., 0)` before `Session.Close` (best
  effort, short timeout). With uinput, release events then `UI_DEV_DESTROY`/close fd; kernel
  releases on device removal. Never leave a held button/key across a crash.
- **Revocation handling**: monitor `Session.Closed`, helper stdout EOF, and transport errors;
  immediately cancel capture loop, set driver revoked, stop dispatch queue, emit event. Do not
  retry input after revocation; require fresh authorization.
- **Helper lifecycle**: parent fixes small env; drains stderr; kills helper with a grace timeout;
  helper exits on SIGTERM/SIGINT without deadlocking; parent enforces per-op timeouts; serialize
  input; fail closed if capture frame source/size/aspect doesn’t match the authorized stream.
- **Watchdog**: if the model/action loop stalls, or emergency stop fires, release held state and
  stop injecting; move only after a fresh model decision; avoid long continuous drags without a
  stop check between them.

---

## 8. Recommended priority ladder and detection probes

### 8.1 Input strategy ladder (first available, in order)

1. **X11 native (`XDG_SESSION_TYPE=x11`, `DISPLAY` set, no `WAYLAND_DISPLAY`)**:
   XTest via `libXtst` (absolute pointer, relative, buttons, wheel, keyboard), `XGrabKey` stop,
   EWMH window geometry, AT-SPI; fallback `xdotool` CLI. Best control; full X11 parity.
2. **Wayland + portal RemoteDesktop + verified emergency stop** (GNOME/KDE and any backend exposing
   RD): pointer absolute/buttons/axis + optional keyboard via helper; capture via portal ScreenCast
   + PipeWire helper. Pointer-only unless user explicitly opts into keyboard.
3. **Wayland wlroots native virtual protocols** (Sway/river; Hyprland where advertised): direct
   C helper using `zwlr_virtual_pointer_v1` (+ `zwp_virtual_keyboard_v1` when needed) with layout
   geometry from `swaymsg`/`hyprctl`; capture via portal ScreenCast or `grim`; stop via compositor
   bind config; if stop unavailable → guide-only.
4. **`/dev/uinput` helper** (triggered when accessible and portal/wlroots protocols unavailable, or
   chosen for GNOME 46 input): absolute virtual pointer + keyboard; capture via portal/grim/other;
   stop via GlobalShortcuts (KDE/Hyprland/GNOME 48+) or compositor IPC; GNOME 46 without stop →
   guide-only. Requires permissions; test absolute mapping per compositor.
5. **CLI fallbacks**: `ydotool` (daemon + uinput; abs pointer, keys, type), `wtype` (wlroots
   keyboard), `dotool` (uinput command language if installed), `wlrctl` (wlroots relative pointer +
   keyboard type). Good for feature detection/fallback; avoid shelling out when a helper exists
   (latency, device races).
6. **libei/EIS via portal** (RD v2 + backend EIS): future/experimental; implement only after
   portal Notify path is solid; use `mapping_id` for multi-monitor absolute regions.
7. **Guide-only**: capture + annotations only; no input. Mandatory fallback when no verified stop
   or no input capability.

### 8.2 Capture strategy ladder

1. **Portal ScreenCast + PipeWire** (GStreamer helper) — continuous, permissioned, gives stream
   geometry; GNOME, KDE, Sway/river via xdp-wlr, Hyprland via xdp-hyprland.
2. **`grim`** (wlroots `wlr-screencopy`) — single frame, fast, no portal dialog; Sway/river/
   Hyprland. Use output geometry from `swaymsg`/`hyprctl`; guard with timeout.
3. **Compositor tools**: `gnome-screenshot` (GNOME), `spectacle -b -n -o` (KDE).
4. **Portal `Screenshot`** — one-shot, user-mediated, returns file URI; slower/desktop prompts.
5. **X11**: `import -window root`, `ffmpeg -f x11grab`, or direct XGetImage/XShm; full X11 only.
6. If no capture source matches the selected display -> fail closed, do not substitute a different
   monitor.

### 8.3 Detection probes (what to check before choosing)

| Check | Probe |
|---|---|
| Session type | `XDG_SESSION_TYPE` (`wayland`/`x11`/unset), `WAYLAND_DISPLAY` set, `DISPLAY` set, `XDG_CURRENT_DESKTOP` (e.g. `GNOME`, `KDE`, `sway`, `Hyprland`), `XDG_RUNTIME_DIR` exists and has a Wayland socket (`-S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY"` or `wayland-*`). |
| Session bus/portal | `DBUS_SESSION_BUS_ADDRESS` set; D-Bus `NameHasOwner("org.freedesktop.portal.Desktop")`; `ListActivatableNames`; if owned, `gdbus introspect`/`Properties.Get` for `ScreenCast.version`, `AvailableSourceTypes`, `AvailableCursorModes`, `RemoteDesktop.version`, `AvailableDeviceTypes`, `GlobalShortcuts` interface presence. |
| Portal backend | Which `xdg-desktop-portal-*` backend is active (desktop config / portal logs); `ConnectToEIS` support (call only when session active, or check backend version). |
| Commands | `command -v`: `grim`, `gnome-screenshot`, `spectacle`, `import`, `ffmpeg`, `ydotool`, `wtype`, `dotool`, `xdotool`, `gdbus`, `busctl`, `swaymsg`, `hyprctl`, `qdbus`/`qdbus6`, `wlrctl`, `kscreen-doctor`, `wlr-randr`, `wayland-info`, `gst-launch-1.0`, `gst-inspect-1.0`. |
| Input permissions | `[ -c /dev/uinput ]` and `[ -r ] && [ -w ]`; `id -nG` for `input`; ydotool socket (`$XDG_RUNTIME_DIR/.ydotool_socket` or `$YDOTOOL_SOCKET`); `/dev/input/event*` readability (optional). Do not try to open/write devices in a probe. |
| Python/GStreamer | `python3` present; `import gi` (PyGObject); `gi.require_version("Gio","2.0")`, GLib; `gi.require_version("Gst","1.0")` and factories `pipewiresrc`, `videoconvert`, `appsink`, optional `pngenc`; or `gst-inspect-1.0` for those elements. |
| Compositor IPC | `SWAYSOCK` set/socket exists; `HYPRLAND_INSTANCE_SIGNATURE` set; `DISPLAY` X11 socket `/tmp/.X11-unix/X<n>`; `swaymsg -t get_version` only if requested (IPC connects to compositor; read-only but avoid in minimal probe). |
| Overlay support | Compile-time/runtime binding of `zwlr_layer_shell_v1` (Wayland client registry probe) or `QT_QPA_PLATFORM`; on GNOME assume missing; X11 shape/ARGB available. |
| Pipes | `pipewire` socket `$XDG_RUNTIME_DIR/pipewire-0` or `pipewire-0.lock`; `gst` runtime availability. |

Decision sketch: if X11 → X11 backend. Else Wayland: capture = portal PipeWire if available else
`grim` else compositor screenshot. Input = portal RemoteDesktop if `globalShortcuts` verified stop
and pointer bit available; else wlroots virtual pointer/keyboard if protocol + geometry + stop;
else `/dev/uinput` if accessible + stop; else CLI fallback; else guide-only. Never enable input
without a stop path.

---

## 9. Headless test plan (Sway + `dbus-run-session`)

### 9.1 Packages (checked read-only with `apt-cache policy` on Ubuntu 24.04)

Available on this host’s apt (candidate versions from `apt-cache policy`):

| Package | Candidate | Purpose |
|---|---|---|
| `sway` | 1.9-1build2 | Headless wlroots compositor (`WLR_BACKENDS=headless`). |
| `grim` | 1.4.0+ds-2build2 | Screenshot via wlr-screencopy. |
| `wlrctl` | 0.2.2-1 | Relative pointer click/move + virtual keyboard typing for tests. |
| `xdg-desktop-portal` | 1.18.4-1ubuntu2.24.04.3 | Portal frontend. |
| `xdg-desktop-portal-wlr` | 0.7.1-1build2 | ScreenCast/Screenshot backend for wlroots (no RemoteDesktop). |
| `xdg-desktop-portal-gnome` | 46.2-0ubuntu1 | GNOME backend (for real desktop testing). |
| `xdg-desktop-portal-kde` | 5.27.11-0ubuntu3 | KDE backend. |
| `xdg-desktop-portal-hyprland` | n/a | Not packaged here; build separately if testing Hyprland. |
| `pipewire`, `wireplumber` | 1.0.5, 0.4.17 | PipeWire daemon/session manager for portal ScreenCast. |
| `gstreamer1.0-pipewire` | 1.0.5-1ubuntu3 | GStreamer `pipewiresrc` plugin. |
| `gstreamer1.0-tools` | 1.24.2-1ubuntu0.3 | `gst-inspect-1.0` / `gst-launch-1.0`. |
| `gstreamer1.0-plugins-base` / `-good` | 1.24.2 | `videoconvert`, `appsink`, `pngenc`. |
| `gir1.2-gstreamer-1.0` | 1.24.2 | PyGObject Gst bindings. |
| `python3-gi`, `gir1.2-gdkpixbuf-2.0` | 3.48.2, 2.42.10 | Portal helper + PNG encoding via GdkPixbuf. |
| `libwayland-dev`, `wayland-protocols` | 1.22.0, 1.45 | Build overlay/virtual-input helpers and scanner. |
| `libcairo2-dev` | 1.18.0 | Overlay drawing. |
| `libpipewire-0.3-dev` | 1.0.5 | Optional direct libpipewire capture helper. |
| `libwlroots-dev` | 0.17.1 | Optional wlroots helpers; does not replace vendoring protocol XML. |
| `wlr-protocols` | n/a | Not packaged here; vendor XMLs (MIT) into `helpers/protocols/`. |
| `libxtst-dev`, `libx11-dev`, `libxext-dev`, `libxrender-dev` | available | X11 XTest / overlay fallback helpers. |
| `libei-dev`, `libeis-dev` | 1.2.1 | Optional EIS experiments. |
| `ydotool`, `wtype`, `xdotool`, `wofi`/`fuzzel`/`bemenu` | 0.1.8, 0.4, xdotool, chooser packages | Fallbacks + xdp-wlr output chooser (or use `chooser_type=none` with `output_name`). |
| `foot` (or another Wayland test app) | 1.16.2 | Visible test surface for click/type verification. |
| `dotool` | n/a | Not packaged here. |

### 9.2 Headless Sway + portal smoke test

Run inside a disposable container/VM (not the user’s desktop). Do **not** change the current host’s
system state for testing.

```bash
# One-time inside the disposable test environment:
# sudo apt install sway grim wlrctl xdg-desktop-portal xdg-desktop-portal-wlr \
#   pipewire wireplumber gstreamer1.0-pipewire gstreamer1.0-tools \
#   gstreamer1.0-plugins-base gstreamer1.0-plugins-good python3-gi \
#   gir1.2-gstreamer-1.0 gir1.2-gdkpixbuf-2.0 foot wofi dbus-daemon
# (and libwayland-dev wayland-protocols libcairo2-dev for helper builds)
```

```bash
dbus-run-session -- bash -euo pipefail -c '
  export XDG_RUNTIME_DIR="$(mktemp -d /tmp/bd-rt.XXXXXX)"
  chmod 700 "$XDG_RUNTIME_DIR"
  export WLR_BACKENDS=headless
  export WLR_LIBINPUT_NO_DEVICES=1
  export WLR_RENDERER=pixman
  export WLR_HEADLESS_OUTPUTS=1
  export XDG_CURRENT_DESKTOP=sway
  export XDG_SESSION_TYPE=wayland
  # start pipewire + session manager for portal ScreenCast (not needed for grim/wlrctl only)
  pipewire >"$XDG_RUNTIME_DIR/pipewire.log" 2>&1 &
  wireplumber >"$XDG_RUNTIME_DIR/wireplumber.log" 2>&1 &
  # xdp-wlr config: auto-select the only output (no chooser required)
  mkdir -p "$HOME/.config/xdg-desktop-portal-wlr"
  printf "[screencast]\nchooser_type=none\noutput_name=HEADLESS-1\n" \
    >"$HOME/.config/xdg-desktop-portal-wlr/config"
  # portal selection for sway (create if /usr/share/xdg-desktop-portal/sway-portals.conf missing)
  mkdir -p "$HOME/.config/xdg-desktop-portal"
  printf "[preferred]\ndefault=gtk\norg.freedesktop.impl.portal.ScreenCast=wlr\norg.freedesktop.impl.portal.Screenshot=wlr\n" \
    >"$HOME/.config/xdg-desktop-portal/sway-portals.conf"
  sway --unsupported-gpu -c /etc/sway/config >"$XDG_RUNTIME_DIR/sway.log" 2>&1 &
  SWAY_PID=$!
  trap "kill $SWAY_PID 2>/dev/null || true" EXIT
  # wait for WAYLAND_DISPLAY socket
  for i in $(seq 1 100); do
    [ -n "${WAYLAND_DISPLAY:-}" ] && [ -S "$XDG_RUNTIME_DIR/$WAYLAND_DISPLAY" ] && break
    [ -n "${WAYLAND_DISPLAY:-}" ] || export WAYLAND_DISPLAY="$(ls "$XDG_RUNTIME_DIR"/wayland-* 2>/dev/null | head -n1)"
    sleep 0.1
  done
  dbus-update-activation-environment WAYLAND_DISPLAY XDG_CURRENT_DESKTOP XDG_RUNTIME_DIR XDG_SESSION_TYPE
  swaymsg -t get_outputs -r
  # screenshot
  grim "$XDG_RUNTIME_DIR/shot.png"
  file "$XDG_RUNTIME_DIR/shot.png"
  # virtual input smoke test: launch a terminal, click/type, screenshot
  foot -a bdtest >/dev/null 2>&1 &
  sleep 0.5
  wlrctl pointer move 50 50
  wlrctl pointer click left
  wlrctl keyboard type "hello"
  grim "$XDG_RUNTIME_DIR/after-input.png"
  # portal probe (read-only; xdp-wlr ScreenCast needs pipewire + config + XDG_CURRENT_DESKTOP)
  gdbus introspect --session --dest org.freedesktop.portal.Desktop \
    --object-path /org/freedesktop/portal/desktop --only-properties | head -n 40
  # optional: run the real ScreenCast request via the python helper on this socket
'
```

Notes on the headless setup:

- `WLR_BACKENDS=headless` + `WLR_LIBINPUT_NO_DEVICES=1` + `WLR_RENDERER=pixman` gives a software
  headless compositor with no physical devices; `sway --unsupported-gpu` avoids DRM/GPU failures.
  The default sway config is enough for a test output; avoid using the user’s real config.
- `dbus-run-session` starts a private session bus; export `XDG_RUNTIME_DIR` (0700) and
  `WAYLAND_DISPLAY` before D-Bus activation of portals so `xdg-desktop-portal-wlr` can connect to
  Sway (`dbus-update-activation-environment`). `sway` sets `WAYLAND_DISPLAY` and `SWAYSOCK` in its
  environment (sourcing `/etc/sway/config` is optional).
- `xdg-desktop-portal-wlr` 0.7.1 has no RemoteDesktop; test its ScreenCast only (monitor selection
  via `chooser_type=none` + `output_name=HEADLESS-1`; output name from `swaymsg -t get_outputs`).
  Portal ScreenCast also requires PipeWire (start `pipewire`/`wireplumber`); `xdg-desktop-portal`
  is D-Bus-activated on demand. Test the portal client with `python3 helpers/portal_bridge.py
  probe` and an authorize/capture session (`tests/fake_portal.py` + `scripts/portal-e2e.sh`
  exercise the RemoteDesktop protocol without a desktop; live PipeWire frames need a working
  portal ScreenCast backend). For RemoteDesktop/GlobalShortcuts, test on a real
  GNOME 48+/KDE session or install newer xdp-wlr/xdp-hyprland in a disposable VM.
  In this repository's Ubuntu 24.04 container with `xdg-desktop-portal-wlr` 0.7.1 and sway 1.9
  headless, helper probe sees ScreenCast v5 with no RemoteDesktop, but `Start` fails on the
  portal side (`unable to receive a valid format from wlr_screencopy`); the frontend exposed
  neither Screenshot nor RemoteDesktop here. See `PORTAL_BRIDGE.md` for the exact test matrix.
- Input without portal on Sway: use `wlrctl pointer move/click` (relative only) or a small custom
  Wayland client using `zwlr_virtual_pointer_v1.motion_absolute` with layout geometry from
  `swaymsg -t get_outputs -r`; `wtype`/`wlrctl keyboard type` for keys. Verify clicks land on the
  `foot` window and that `grim` changes accordingly. To test `/dev/uinput` you need root/udev
  permissions in the disposable VM; create a virtual pointer, move it, and confirm libinput
  recognized it (compositor log / cursor movement).
- Assertions: `grim` produces a valid, non-empty PNG with expected `HEADLESS-1` dimensions; input
  lands only inside the test output; portal ScreenCast returns one stream with `source_type=1`
  and positive `size`; capture frame dimensions match stream aspect; revocation (`Session.Closed`
  / killing portal) stops capture and input immediately; helper exits without zombie.
- Probe script expected output notes: see `scripts/wayland-probe.sh` header and the sample section
  below.

### 9.3 Probe script (`scripts/wayland-probe.sh`)

Read-only bash probe: prints session env, command availability, portal ownership/interface
properties via `gdbus`, `/dev/uinput` mode/access, Wayland socket presence, and Python
Gi/Gst availability. It never captures the screen, injects input, starts D-Bus activation
(`NameHasOwner`/`ListActivatableNames` only; introspection only if the portal is already owned),
prints secrets, or writes files. On the current headless host, expected output is:

- session env mostly unset (`XDG_SESSION_TYPE=`, no `WAYLAND_DISPLAY`/`DISPLAY`, no Wayland socket);
  session bus present at `/run/user/1000/bus`.
- commands: `ffmpeg`, `gdbus`, `busctl`, `python3` present; `grim`, `gnome-screenshot`, `spectacle`,
  `import`, `ydotool`, `wtype`, `dotool`, `xdotool`, `swaymsg`, `hyprctl`, `qdbus`, `wlrctl`
  missing.
- portal: `owner: no`, `activatable: no`, portal properties skipped (read-only probe does not
  activate D-Bus services).
- `/dev/uinput`: exists, mode `crw-------` root:root, not accessible to current user.
- python: `gi 3.48.2`, `Gio/GLib ok`, `Gst missing (Namespace Gst not available)`; GStreamer
  elements reported missing unless `gst-inspect-1.0` exists.

On a real desktop it should show `owner: yes` (or activatable), interface list with ScreenCast/
RemoteDesktop versions and Available* masks, GlobalShortcuts presence/absence, the Wayland socket
path, and whether `/dev/uinput` and GStreamer `pipewiresrc` are usable.

---

## 10. Recommended implementation ladder — summary

**Capture**
1. Portal ScreenCast + PipeWire (GStreamer `pipewiresrc` via Python Gi helper; JSON-line frames,
   PNG or raw BGRA) — GNOME, KDE, xdp-wlr, xdp-hyprland.
2. `grim` (wlroots) with geometry from `swaymsg -t get_outputs` / `hyprctl monitors`.
3. Compositor CLI (`gnome-screenshot`, `spectacle`) / portal Screenshot.
4. X11 `import` / `ffmpeg x11grab` / XGetImage; never fall back to another monitor silently.

**Input**
1. X11 native XTest (+ `XGrabKey` stop) — full control.
2. Wayland portal RemoteDesktop (pointer absolute/buttons/axis; optional keyboard) with verified
   GlobalShortcuts emergency stop — pointer-only by default; guide-only without stop.
3. wlroots virtual pointer/keyboard protocols (Sway/river/Hyprland) with compositor binds for stop.
4. `/dev/uinput` helper (absolute pointer + keyboard) when device access exists and stop verified.
5. CLI fallbacks (`ydotool`, `wtype`, `dotool`, `wlrctl`, `xdotool` on X11/XWayland).
6. libei/EIS via `ConnectToEIS` when backend supports it (experimental).
7. Guide-only (capture + annotations, no input).

**Overlay**: C `bd-overlay` with `zwlr_layer_shell_v1` overlay + empty input region on KDE/wlroots/
Hyprland; X11 override-redirect+Shape fallback; GNOME → annotate captured frames / no live overlay.

---

## 11. Top pitfalls

1. **Unverified emergency stop**: never enable pointer/keyboard on Wayland without a working stop
   path. X11 `XGrabKey`/Electron `globalShortcut` silently fail under native Wayland focus;
   GNOME 46 has no GlobalShortcuts portal.
2. **Assuming X11 parity on Wayland**: no global pointer readback, no key state, no foreground
   window, no window activation, no focus confirmation, no occlusion/window geometry standard.
3. **Absolute portal motion without stream id** or using global coordinates: coordinates are
   stream-local logical coordinates; map using stream `size`/`position`, verify aspect/position,
   reject ambiguous multi-monitor streams.
4. **Stream vs frame scaling**: `size`/`position` are compositor logical units; captured frame
   pixels can differ (HiDPI/scale/transform/stride padding). Convert at the boundary; repack
   stride; validate aspect and `nodeId`.
5. **Token/path rules**: `handle_token`/`session_handle_token` must be valid object-path elements
   starting with a letter; compute Request path from sender + token; subscribe before calling;
   handle returned path mismatch; handle `Response` codes and `Request.Close()`.
6. **Portal lifecycle**: subscribe `Session.Closed`; release held buttons/keysyms before
   `Session.Close`; treat helper EOF/transport error as revocation; on `ConnectToEIS` never mix
   `Notify*` calls.
7. **PipeWire specifics**: prefer `pipewire-serial` (`target-object`) on ScreenCast v6, else
   `path=<nodeId>`; drain stderr; drop stale frames; use `max-buffers=1 drop=true sync=false`;
   close fd/pipeline on close; remember `OpenPipeWireRemote` is not a Request.
8. **GNOME overlay**: no layer-shell, no standard always-on-top; don't try to fake it with normal
   windows. Fallback to frame annotation.
9. **uinput**: root-only `/dev/uinput`; add udev rule with `uaccess`/group rather than world
   write; release keys/buttons and destroy device on exit; absolute mapping across monitors is
   libinput-dependent; device creation needs a short settle delay.
10. **Headless tests**: `WLR_BACKENDS=headless`, `WLR_LIBINPUT_NO_DEVICES=1`, `WLR_RENDERER=pixman`,
    private `XDG_RUNTIME_DIR` (0700), `dbus-run-session`, `XDG_CURRENT_DESKTOP=sway` exported to
    D-Bus activation env, portal config (`sway-portals.conf`), xdp-wlr `chooser_type=none` +
    output name, and PipeWire running for ScreenCast. `xdp-wlr` 0.7.1 has no RemoteDesktop.
11. **Probe side effects**: `gdbus` introspection can trigger D-Bus activation; check owner with
    `NameHasOwner` first, and never invoke capture/input tools in a read-only probe.
