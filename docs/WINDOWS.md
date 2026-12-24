# Windows desktop backend

Scope: the Windows implementation of the `blood-drive` platform layer. It uses
PowerShell scripts under `helpers/windows/` that compile small C# P/Invoke
helpers with `Add-Type` and call .NET/WPF/WinForms/UIAutomation APIs, so the
Blood code stays buildable and testable on Linux and contains no Windows-only
FFI.

> **Verification status:** implemented and covered on Linux by pure command /
> selection / mapping tests only. The PowerShell scripts have **not been parsed
> or executed by PowerShell**, and none of the backend has been **run on real
> Windows hardware** in this change. See
> [Verification status](#verification-status) for the honest list of what
> remains unverified.

## Requirements, permissions and integrity level

- **Windows 10/11 with an interactive desktop session.** Capture, input and
  overlay fail or produce empty results when run from a service or Session 0
  (`CopyFromScreen` has no desktop, `SendInput` has no interactive desktop,
  WPF cannot show a window). UIAutomation likewise needs a desktop session.
- **Windows PowerShell 5.1 (`powershell.exe`) or PowerShell 7 (`pwsh`)**.
  `blood-drive` prefers `powershell.exe`, then `powershell`, `pwsh`,
  `pwsh.exe` when detecting tools on PATH, and falls back to the literal
  `powershell.exe` name (resolved via Windows search/PATH at launch). Override
  with `BLOOD_DRIVE_WINDOWS_POWERSHELL=/full/path/to/powershell.exe` (or
  `pwsh.exe`). A missing PowerShell produces a clear error naming the
  requirement; it is never silently ignored.
- **Execution policy.** Each helper is invoked directly with
  `-NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass -File <script>`
  (plus `-STA` for the WPF overlay). This is a per-process policy override, not
  a machine-wide setting. If a Group Policy or AppLocker rule blocks scripts or
  `Add-Type`, the helper reports the PowerShell stderr message.
- **No UAC elevation required for normal use.** Windows UIPI (User Interface
  Privilege Isolation) blocks synthetic input from a lower-integrity process
  into a higher-integrity (elevated / "Run as Administrator") window. Run
  `blood-drive` at the **same integrity level** as the target application: if
  the target is elevated, the terminal running `blood-drive` must also be
  elevated; otherwise do not elevate either. `SendInput` may silently target
  the wrong window or fail when this mismatch exists. The helper reports a
  UIPI hint in its error text and `status` reports `elevated` and `interactive`.
- **UIAutomation** does not show a permission prompt on Windows, but a
  non-elevated process cannot read the UI tree of an elevated window (returns
  partial/empty nodes) and secure desktop/lock screen elements are inaccessible.
- **Capture.** There is no macOS-style Screen Recording prompt, but
  `Graphics.CopyFromScreen` returns black for protected content, the lock
  screen / secure desktop, and some hardware-accelerated or DRM surfaces. The
  helper uses best-effort per-monitor DPI awareness
  (`SetProcessDpiAwarenessContext(PER_MONITOR_AWARE_V2)` with
  `SetProcessDPIAware()` fallback) so `SystemInformation.VirtualScreen` and
  `CopyFromScreen` operate in physical pixels; if the API is unavailable the
  process may be DPI-virtualized under display scaling.

## Helper environment and secrets

Helpers are launched directly via `std.sys.Command` / `std.sys.spawn_io`
(never through a shell) and never receive provider keys on argv. The Blood
wrapper adds an explicit environment overlay before launch:

- selected Windows/PowerShell runtime variables are kept
  (`SystemRoot`, `SystemDrive`, `windir`, `ComSpec`, `PATH`, `PATHEXT`, `TEMP`,
  `TMP`, `USERPROFILE`, `APPDATA`, `LOCALAPPDATA`, `ProgramFiles*`,
  `ProgramData`, `HOMEDRIVE`, `HOMEPATH`, `NUMBER_OF_PROCESSORS`,
  `PROCESSOR_ARCHITECTURE`, `OS`, `SESSIONNAME`);
- every inherited variable whose name contains `KEY`, `TOKEN`, `SECRET`,
  `PASSWORD`, `CREDENTIAL`, `AUTH`, or `COOKIE`, or starts with
  `BLOOD_DRIVE_`, is blanked (set empty) in the helper process overlay;
- telemetry opt-out variables (`POWERSHELL_TELEMETRY_OPTOUT=1`,
  `DOTNET_CLI_TELEMETRY_OPTOUT=1`) are set.

The PowerShell scripts never read/log environment variables or provider
secrets. They also do not inherit provider command-line arguments. The helper
`status` command prints only `{helper, ok, interactive, elevated}`.

## Environment overrides

| Variable | Default | Purpose |
| --- | --- | --- |
| `BLOOD_DRIVE_WINDOWS_HELPER` | `helpers/windows/bd-windows-input.ps1` | input helper (mirrors macOS naming) |
| `BLOOD_DRIVE_WINDOWS_CAPTURE_HELPER` | `helpers/windows/bd-windows-capture.ps1` | capture helper |
| `BLOOD_DRIVE_WINDOWS_OVERLAY_HELPER` | `helpers/windows/bd-windows-overlay.ps1` | overlay helper |
| `BLOOD_DRIVE_WINDOWS_AX_HELPER` | `helpers/windows/bd-windows-ax.ps1` | Accessibility tree helper |
| `BLOOD_DRIVE_WINDOWS_POWERSHELL` | auto (`powershell.exe`, then `pwsh`) | PowerShell executable |
| `BLOOD_DRIVE_WINDOWS_CAPTURE_PRIMARY` | off | `1`/`true`/`yes`/`on`: capture only the primary display when no region is set (default is the full virtual screen) |
| `BLOOD_DRIVE_OVERLAY_LINGER_MS` | `4000` | how long annotations stay visible |
| `BLOOD_DRIVE_CAPTURE`, `BLOOD_DRIVE_INPUT`, `BLOOD_DRIVE_OVERLAY` | — | explicit backend override (`windows-powershell`, `windows-input`, `windows-overlay`, or `none`) |
| `BLOOD_DRIVE_PLATFORM=windows` | — | force Windows platform detection on a non-Windows host for `doctor`/argv smoke checks (does not make PowerShell available) |

If a helper script is missing at its configured path, capture/input/overlay/AX
fail with an error naming the expected path, the default file and the override
variable. Defaults are relative to the current working directory (run
`blood-drive` from the repository root or set absolute paths).

## Backend selection

On Windows (`std.os.windows()`), `detect_platform` sets `PlatformKind.Windows`
and `SessionKind.Windows` (or `BLOOD_DRIVE_PLATFORM=windows` on another host
for read-only probing) and selects:

| Capability | Default backend | Override |
| --- | --- | --- |
| Capture | `windows-powershell` | `BLOOD_DRIVE_CAPTURE` |
| Input | `windows-input` | `BLOOD_DRIVE_INPUT` |
| Overlay | `windows-overlay` | `BLOOD_DRIVE_OVERLAY` |

`BLOOD_DRIVE_PLATFORM=fake` still selects the deterministic fake backend and
leaves Linux/macOS/fake paths unchanged. `backend_*` dispatches Windows before
the Linux backends; Windows runtime functions in `windows.blood` never call
`LinuxInput` or `/dev/uinput`. The root program still provides `LinuxInput` so
the single binary builds on Linux, as with the macOS backend.

## Capture

Helper: `helpers/windows/bd-windows-capture.ps1`

```powershell
powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass `
  -File helpers/windows/bd-windows-capture.ps1 `
  --out <temp.png> [--region x,y,w,h] [--primary]
```

- Default: `System.Windows.Forms.SystemInformation.VirtualScreen` bounds
  (union of all monitors, including monitors with negative coordinates),
  `System.Drawing.Bitmap` of that size and `Graphics.CopyFromScreen`.
- `--region x,y,w,h` (from `BLOOD_DRIVE_REGION`) captures that rectangle in
  virtual-screen pixels.
- `--primary` (from `BLOOD_DRIVE_WINDOWS_CAPTURE_PRIMARY=1` when no region is
  set) uses `Screen.PrimaryScreen.Bounds`.
- The helper writes the PNG to `--out` and prints one JSON metadata line
  (`path`, `width`, `height`, `x`, `y`). Blood reads the temp file (under
  `TEMP`, then `TMP`, then `.`), parses the PNG IHDR dimensions via
  `png_dimensions`, removes the temp file and returns backend
  `windows-powershell`.
- Errors mention PowerShell / `System.Windows.Forms` / `System.Drawing` and an
  interactive desktop session (or the captured helper stderr). An optional
  `ffmpeg -f gdigrab` fallback was considered but is **not implemented**.

## Input

Helper: `helpers/windows/bd-windows-input.ps1`

Commands match the macOS helper argument style (pixels are global virtual-screen
coordinates; normalized actions are mapped from the current view by
`view_to_global_px`, then rounded):

| Action | Helper command | Notes |
| --- | --- | --- |
| `Move { x, y }` | `move <px> <py>` | `SetCursorPos` |
| `Click { x, y, button, count }` | `click <px> <py> left\|right\|middle <count>` | `SetCursorPos` + `SendInput` down/up, count clamped 1..3; double-click via count 2 |
| `Drag { x, y, x2, y2, button, duration_ms }` | `drag <px> <py> <px2> <py2> <button> <duration>` | `SetCursorPos` + `SendInput` down, interpolated steps (min 8, max 60, duration clamped 3000 ms), up |
| `Scroll { x?, y?, dx, dy }` | `scroll <dx> <dy> [<px> <py>]` | optional pointer move first; **positive dy scrolls down**, positive dx right. Windows wheel deltas are inverted for dy (`MOUSEEVENTF_WHEEL`), `MOUSEEVENTF_HWHEEL` for dx; steps clamped 30 |
| `TypeText { text }` | `type <text>` | `KEYEVENTF_UNICODE` per UTF-16 code unit, so full Unicode works; `\n`/`\r` become Enter and `\t` becomes Tab key events |
| `Key { combo }` | `key <combo>` | modifiers `ctrl`/`control`/`primary`, `shift`, `alt`/`option`, `win`/`meta`/`cmd`/`command`/`super`; letters/digits, punctuation, `enter`, `tab`, `space`, `esc`, `backspace`, `delete`, `insert`, `home`, `end`, `pageup`/`pagedown`, arrows, `f1`–`f24`, `plus`/`minus`/etc.; uppercase single letters and shifted punctuation add Shift; arrows/insert/delete/home/end/pgup/pgdn/Win/etc. set `KEYEVENTF_EXTENDEDKEY` |
| `Wait { ms }` | (handled in Blood) | sleeps up to 3000 ms |

The C# helper compiles once per helper process with `Add-Type` and P/Invokes
`user32.dll` (`SetCursorPos`, `SendInput`, `mouse_event` fallback for
mouse-only batches, DPI awareness). It also supports `status` (`{\"helper\":
\"bd-windows-input\",\"ok\":true,\"interactive\":...,\"elevated\":...}`).
Errors explicitly mention UIPI / elevated target windows / same integrity
level and the interactive desktop requirement.

## Overlay annotations

Helper: `helpers/windows/bd-windows-overlay.ps1`

Accepts the same command format as `helpers/bd-overlay.c` / macOS:

```text
mark <x> <y> <color> [label]
arrow <x1> <y1> <x2> <y2> [color]
draw <color> <x1> <y1> <x2> <y2> ...
clear
```

Coordinates are normalized `0..1000` over the overlay bounds (same as Linux
and macOS). `text` is not present on the base branch and is not implemented.

Blood writes the commands to a temp file and spawns the helper detached via
`std.sys.spawn_io` with `SpawnOptions.detached = true` and null stdio, using:

```powershell
powershell.exe -NoLogo -NoProfile -NonInteractive -STA -ExecutionPolicy Bypass `
  -File helpers/windows/bd-windows-overlay.ps1 `
  --linger-ms <ms> --file <cmds.txt> --pid-file <temp>/blood-drive-windows-overlay.pid
```

(The helper also accepts repeatable `--cmd LINE` for direct use.) Details:

- Creates a WPF `Window` with `WindowStyle=None`, `AllowsTransparency=true`,
  transparent background, `Topmost=true`, `ShowInTaskbar=false`,
  `ShowActivated=false`, `IsHitTestVisible=false`, `Focusable=false`, spanning
  `SystemInformation.VirtualScreen`.
- On `SourceInitialized`, adds `WS_EX_TRANSPARENT | WS_EX_LAYERED |
  WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW` via `GetWindowLong`/`SetWindowLong` and
  sets exact physical bounds/topmost with `SetWindowPos`.
- Draws `mark` (ellipse + optional label chip), `arrow` (line + two head lines)
  and `draw` (polyline) on a WPF `Canvas`, scaling normalized coordinates to
  `Canvas.ActualWidth`/`ActualHeight`. `clear` empties the shape list.
- Writes its own PID to `--pid-file` and removes it on clean exit. Blood's
  clear path (`windows_overlay_clear` / `desktop_stop`) reads that PID file and
  runs `taskkill /PID <pid> /F`, then removes the file; it never kills every
  `powershell.exe`. Without a PID file it is a no-op.
- Multi-monitor/DPI caveat: WPF sizes/positions are device-independent units
  while `SetWindowPos` works in physical pixels; normalized drawing still maps
  to the canvas extents, but exact overlay alignment across mixed-DPI monitors
  is unverified.

## Accessibility tree (best effort)

Helper: `helpers/windows/bd-windows-ax.ps1`

```powershell
powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass `
  -File helpers/windows/bd-windows-ax.ps1 --max-depth 3
```

- Loads `UIAutomationClient`, `UIAutomationTypes`, `WindowsBase`; gets the
  foreground window via `GetForegroundWindow` + `AutomationElement.FromHandle`,
  falling back to `AutomationElement.RootElement`.
- Walks children with `TreeWalker.ControlViewWalker`, depth clamped `1..8`, at
  most 2000 nodes. Output is one JSON object:

```json
{
  "name": "...",
  "control_type": "Button",
  "bounding_rectangle": { "x": 10, "y": 20, "width": 80, "height": 24 },
  "is_enabled": true,
  "children": []
}
```

- Missing coordinates/names are emitted as `null`/empty strings; inaccessible
  branches are skipped rather than failing the whole dump. UIA failures print
  a message mentioning the interactive desktop requirement.
- Blood wrapper: `windows_ax_dump(max_depth)` in `windows.blood` validates the
  helper output as JSON. CLI: `./blood-drive ax [--max-depth N]` on Windows
  (macOS still dispatches to the macOS AX helper; other platforms print
  `ax is only available on Windows/macOS`). Treat the tree shape/behaviour as
  best effort until run on real Windows.

## Supported / not yet supported

| Feature | Status |
| --- | --- |
| Full virtual-screen / region / primary PNG capture via PowerShell + WinForms | implemented; pure argv tests on Linux; **unverified on Windows** |
| Pointer move, click, double/right/middle click, drag, wheel/horizontal scroll | implemented via `SetCursorPos`/`SendInput`; **unverified on Windows** |
| Unicode typing and key/chord shortcuts with VK/extended keys | implemented; **unverified on Windows** |
| Click-through always-on-top WPF overlay (mark/arrow/draw/clear) | implemented with PID-file clear; **unverified on Windows** |
| Bounded UIAutomation foreground-window tree JSON dump | implemented (best effort); **unverified on Windows** |
| `ffmpeg -f gdigrab` capture fallback | not implemented |
| Windows Graphics Capture / continuous streaming / multi-display stitching | planned |
| UIA focus/verification tools (`desktop_locate`, `desktop_verify`) | planned (same provider-level roadmap as other platforms) |
| DPI-per-monitor exact overlay/capture alignment, secure desktop, elevated windows from non-elevated helper | not supported / unverified; documented limitation |

## Verification status

Verified on the Linux test host (not Windows):

- `BLOOD_CPU=generic blood check` — ok.
- `BLOOD_CPU=generic blood test` — 41 tests, including 6 new pure Windows
  tests in `windows_tests.blood`.
- `BLOOD_CPU=generic blood lint` — 0 findings.
- `BLOOD_CPU=generic blood build --release -o blood-drive` — built.
- `scripts/e2e_fake_agent.sh` and `scripts/wayland-e2e.sh` — unchanged Linux
  paths still pass (see the commit/README verification notes).
- Pure Windows tests cover: platform/backend selection and PowerShell
  preference, `powershell.exe/pwsh` argv construction, capture argv for
  full/region/primary, normalized→global pixel mapping and input helper argv
  for every action, overlay command formatting and detached spawn/pid-file
  argv, AX depth clamping, AX JSON validation and sensitive environment name
  filtering.
- Forced detection smoke on Linux: `BLOOD_DRIVE_PLATFORM=windows ./blood-drive
  doctor` reports `platform: windows (windows)`, Windows backends, PowerShell
  not found note and helper presence note; `./blood-drive ax` on Linux prints
  `ax is only available on Windows/macOS`.

**Not verified** (no Windows host and no `pwsh`/`powershell.exe` in this
environment):

- PowerShell parsing/execution of any of the four `.ps1` scripts (the scripts
  were **not** syntax-checked by PowerShell here).
- Compiling the embedded C# `Add-Type` snippets against Windows PowerShell 5.1
  and PowerShell 7 runtimes.
- Real `Graphics.CopyFromScreen` output, multi-monitor negative coordinates,
  DPI scaling behavior and protected-content black frames.
- Real `SetCursorPos`/`SendInput` behavior, click state/double-click timing,
  drag interpolation, wheel direction, Unicode text with surrogate pairs,
  key/chord mapping and UIPI/elevation behavior across integrity levels.
- WPF overlay visibility, click-through, always-on-top behavior, WPF/Win32
  bounds alignment, drawing/label rendering and PID-file clearing races.
- UIA tree access permissions, node shape on real apps, performance/caps and
  elevated-window visibility.
- Windows helper environment stripping as observed inside a real helper
  process (only the filter function is unit-tested on Linux).

The Windows helpers must be run and exercised on a real Windows desktop before
these paths are considered verified.
