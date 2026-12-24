# macOS desktop backend

Scope: the macOS implementation of the `blood-drive` platform layer. It uses
small native helper binaries under `helpers/macos/` plus the built-in
`screencapture` CLI, so the Blood code itself stays buildable on Linux and does
not need macOS-only FFI.

> **Verification status:** implemented and covered on Linux by pure command /
> selection tests, but **not compiled or run on a real macOS host** in this
> change. See [Verification status](#verification-status) for the honest list
> of what remains unverified.

## Required macOS permissions

Grant these to the terminal app that launches `blood-drive` (or to the
`blood-drive` / helper binary if launched directly, for example from Finder),
then relaunch that app so the new permission takes effect.

1. **Screen Recording** — required by `/usr/sbin/screencapture`.
   `System Settings -> Privacy & Security -> Screen Recording`.
   Without it, `screencapture` fails or produces no usable PNG; blood-drive maps
   that failure to an error mentioning Screen Recording permission.
2. **Accessibility** — required by `bd-macos-input` to post synthetic mouse /
   keyboard events and to read the Accessibility tree.
   `System Settings -> Privacy & Security -> Accessibility`.
   The helper checks `AXIsProcessTrusted()` and exits with a clear message
   naming this setting; blood-drive propagates the helper's stderr message.
   The overlay helper draws an AppKit window and does not itself need
   Accessibility permission, but the app launching it typically already has it
   for input.

Check Accessibility trust from a terminal:

```sh
helpers/macos/bd-macos-input status
# {"accessibility":true} or {"accessibility":false}
```

## Building the helpers (on macOS)

Requires macOS with Xcode Command Line Tools (`clang`, macOS SDK, AppKit,
ApplicationServices, CoreGraphics, Foundation).

```sh
sh helpers/macos/build-helper.sh
```

This builds:

- `helpers/macos/bd-macos-input` — CoreGraphics input + Accessibility dump
- `helpers/macos/bd-macos-overlay` — AppKit click-through overlay

The default paths are relative to the current working directory
(`helpers/macos/...`). Override them with:

| Variable | Default | Purpose |
| --- | --- | --- |
| `BLOOD_DRIVE_MACOS_HELPER` | `helpers/macos/bd-macos-input` | input / AX helper |
| `BLOOD_DRIVE_MACOS_OVERLAY_HELPER` | `helpers/macos/bd-macos-overlay` | overlay helper |
| `BLOOD_DRIVE_OVERLAY_LINGER_MS` | `4000` | how long annotations stay visible |

If a helper is missing, input/overlay/AX calls fail with a clear error naming
the expected path, the build script and the override variable.

## Backend selection

On macOS (`std.os.macos()`), `detect_platform` sets `PlatformKind.Macos` and
`SessionKind.Macos`, selecting:

| Capability | Default backend | Override |
| --- | --- | --- |
| Capture | `macos-screencapture` | `BLOOD_DRIVE_CAPTURE` |
| Input | `macos-cgevent` | `BLOOD_DRIVE_INPUT` |
| Overlay | `macos-overlay` | `BLOOD_DRIVE_OVERLAY` |

`BLOOD_DRIVE_PLATFORM=fake` still selects the deterministic fake backend for
tests/smoke runs. `backend_*` dispatches macOS backends before the Linux
backends; the macOS path never calls `/dev/uinput` or Linux FFI. (The root
program still provides `LinuxInput` so the current single binary builds on
Linux; Linux-only FFI can be target-gated later without changing the macOS
dispatch.)

## Capture

Command:

```sh
/usr/sbin/screencapture -x -t png [-R x,y,w,h] /tmp/blood-drive-macos-<time>.png
```

- `-x` disables the shutter sound; `-t png` forces PNG output.
- `BLOOD_DRIVE_REGION=x,y,width,height` adds `-R x,y,width,height` (global
  screen points). The captured PNG's real dimensions are parsed from the PNG
  IHDR (`png_dimensions`); the temp file is removed after reading.
- If `screencapture` exits non-zero, writes no file, or produces a non-PNG,
  the error message mentions **Screen Recording** permission.
- Full-screen capture uses `screencapture`'s default (primary display).
  Capturing the union of multiple displays or a continuous stream is not
  implemented here; ScreenCaptureKit is the future replacement.

## Input

`macos-cgevent` maps normalized actions (and the current view offset) to global
screen pixels exactly like the Linux backends, then invokes
`bd-macos-input` directly with argv (never through a shell):

| Action | Helper command | Notes |
| --- | --- | --- |
| `Move { x, y }` | `move <px> <py>` | `CGEventCreateMouseEvent` + `CGEventPost` |
| `Click { x, y, button, count }` | `click <px> <py> left\|right\|middle <count>` | click state 1..3 (double click supported) |
| `Drag { x, y, x2, y2, button, duration_ms }` | `drag <px> <py> <px2> <py2> <button> <duration>` | interpolated drag, duration clamped to 3000 ms |
| `Scroll { x?, y?, dx, dy }` | `scroll <dx> <dy> [<px> <py>]` | optional pointer move first; positive `dy` scrolls down, positive `dx` right |
| `TypeText { text }` | `type <text>` | full Unicode via `CGEventKeyboardSetUnicodeString` (newline/tab use key events) |
| `Key { combo }` | `key <combo>` | modifiers `cmd`/`meta`/`super`, `ctrl`/`primary`, `alt`/`option`, `shift`; keys `a-z`, `0-9`, punctuation, `enter`, `tab`, `space`, `esc`, `backspace`, `delete` (forward), arrows, `home`/`end`, `pageup`/`pagedown`, `f1`–`f20`; uppercase single letters add Shift |
| `Wait { ms }` | (handled in Blood) | sleeps up to 3000 ms |

The helper checks Accessibility trust before posting events and returns exit
code `3` with a message pointing at **System Settings → Privacy & Security →
Accessibility** when untrusted.

## Overlay annotations

`macos-overlay` accepts the same command format as the Wayland helper
`helpers/bd-overlay.c`:

```text
mark <x> <y> <color> [label]
arrow <x1> <y1> <x2> <y2> [color]
draw <color> <x1> <y> <x2> <y> ...
clear
```

Coordinates are normalized `0..1000` over the overlay bounds, matching the
Linux overlay. Blood writes the commands to a temp file and spawns the helper
detached:

```sh
sh -c '"$0" --linger-ms "$1" --file "$2" >/dev/null 2>&1 &' \
  <helper> <linger_ms> <cmd_file>
```

The helper creates a borderless, transparent, non-activating `NSWindow` that
ignores mouse events (`ignoresMouseEvents = YES`, `canBecomeKeyWindow = NO`,
`NSWindowCollectionBehaviorCanJoinAllSpaces | Stationary |
FullScreenAuxiliary | IgnoresCycle`) spanning the union of all screens, with
`NSScreenSaverWindowLevel`, and draws marks/arrows/draw paths with AppKit /
CoreGraphics. `clear` and `backend_stop_overlay` kill the helper with
`pkill -x bd-macos-overlay`. Note that overlay coordinates are relative to the
full screen union (the same limitation as the Linux helper when a capture
region is set).

## Accessibility tree (best effort)

`bd-macos-input ax [max_depth]` dumps the frontmost application's
Accessibility tree as JSON: `role`, `title`, `position {x,y}`, `size
{width,height}` and `children`, bounded to depth `1..8` and 2000 nodes.
Requires Accessibility permission.

Blood wrapper: `macos_ax_dump(max_depth)` in `macos.blood`.
CLI wrapper (macOS only):

```sh
./blood-drive ax --max-depth 3
```

This is implemented in the helper and wrapped in Blood, but is **unverified on
real macOS hardware**; treat the JSON shape/behaviour as best effort until run
on a Mac.

## Supported / not yet supported

| Feature | Status |
| --- | --- |
| Full-screen / region PNG capture via `screencapture` | implemented, unverified on macOS |
| Mouse move, click, double click, right/middle, drag, scroll | implemented, unverified on macOS |
| Unicode typing and key/chord shortcuts | implemented, unverified on macOS |
| Click-through always-on-top annotation overlay | implemented, unverified on macOS |
| Bounded Accessibility tree JSON dump | implemented, unverified on macOS |
| ScreenCaptureKit continuous/bundled capture | planned |
| Multi-display full-desktop capture as one image | planned |
| AX streaming / automation tree (`desktop_verify`, `desktop_locate`) | planned |
| Native macOS Accessibility permission prompt flow | planned (currently errors and instructs) |

## Usage examples

```sh
# On macOS, from the repo root after building helpers and granting permissions:
BLOOD_CPU=generic blood build --release -o blood-drive
./blood-drive doctor
./blood-drive observe --out /tmp/screen.png
./blood-drive move 640 360
./blood-drive click 640 360 --right
./blood-drive type "hello world"
./blood-drive key "cmd+shift+4"
./blood-drive annotate --actions '[{"name":"mark","x":500,"y":500,"label":"target"}]'
./blood-drive ax --max-depth 2
```

## Verification status

Verified on the Linux test host (not macOS):

- `BLOOD_CPU=generic blood check`, `blood test` (31 tests, including the new
  pure macOS tests in `macos_tests.blood`), `blood lint` (0 findings).
- `BLOOD_CPU=generic blood build --release -o blood-drive` and
  `scripts/e2e_fake_agent.sh` (fake backend).
- Pure macOS tests cover: backend selection, `screencapture` argv/region
  construction and permission-message text, normalized→global pixel mapping and
  helper argv for each input action, overlay command formatting and detached
  spawn argv, and AX depth clamping.

**Not verified** (no macOS host or macOS SDK in this environment):

- Compiling/linking `bd-macos-input.m` and `bd-macos-overlay.m` with clang.
- `screencapture` exit codes/PNG output/permission behaviour on macOS.
- `CGEvent` posting, click state/double-click, drag interpolation, scroll sign
  convention, Unicode typing and keycode table on real apps.
- AppKit overlay visibility across Spaces/full-screen apps, click-through
  behaviour, text rendering and pixel alignment.
- Accessibility trust checks and the `ax` JSON tree on a real app.

The macOS helpers must be built and exercised on a real Mac before these paths
are considered verified.
