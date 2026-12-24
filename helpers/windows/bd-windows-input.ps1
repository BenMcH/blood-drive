# bd-windows-input.ps1 — Windows mouse/keyboard input helper for blood-drive.
#
# Invoked by blood-drive via PowerShell with argv (never through a shell):
#   powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass `
#     -File bd-windows-input.ps1 <command> [args...]
#
# Commands (pixel coordinates in the Windows desktop virtual-screen space):
#   status
#   move <x> <y>
#   click <x> <y> <left|right|middle> [count]
#   drag <x1> <y1> <x2> <y2> <left|right|middle> [duration_ms]
#   scroll <dx> <dy> [<x> <y>]        positive dy scrolls down, positive dx right
#   type <text>                        Unicode via SendInput KEYEVENTF_UNICODE
#   key <combo>                        e.g. "ctrl+l", "alt+tab", "cmd+shift+4"
#
# Uses user32 SetCursorPos + SendInput (with a mouse_event fallback) and
# best-effort per-monitor DPI awareness. Requires an interactive desktop
# session. UIPI blocks synthetic input into higher-integrity (elevated) windows
# when this helper is not elevated, so run blood-drive at the same integrity
# level as the target window. Never logs environment variables or secrets.

$ErrorActionPreference = 'Stop'

$source = @'
using System;
using System.Runtime.InteropServices;
using System.Threading;

public static class BloodDriveWinInput {
    [StructLayout(LayoutKind.Sequential)]
    public struct MOUSEINPUT {
        public int dx;
        public int dy;
        public uint mouseData;
        public uint dwFlags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct KEYBDINPUT {
        public ushort wVk;
        public ushort wScan;
        public uint dwFlags;
        public uint time;
        public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct HARDWAREINPUT {
        public uint uMsg;
        public ushort wParamL;
        public ushort wParamH;
    }

    [StructLayout(LayoutKind.Explicit)]
    public struct INPUTUNION {
        [FieldOffset(0)] public MOUSEINPUT mi;
        [FieldOffset(0)] public KEYBDINPUT ki;
        [FieldOffset(0)] public HARDWAREINPUT hi;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct INPUT {
        public uint type;
        public INPUTUNION u;
    }

    [DllImport("user32.dll", SetLastError = true)]
    public static extern bool SetCursorPos(int X, int Y);

    [DllImport("user32.dll", SetLastError = true)]
    public static extern uint SendInput(uint nInputs, INPUT[] pInputs, int cbSize);

    [DllImport("user32.dll", SetLastError = true)]
    public static extern void mouse_event(uint dwFlags, uint dx, uint dy, uint dwData, UIntPtr dwExtraInfo);

    [DllImport("user32.dll", SetLastError = true)]
    public static extern bool SetProcessDpiAwarenessContext(IntPtr value);

    [DllImport("user32.dll", SetLastError = true)]
    public static extern bool SetProcessDPIAware();

    [DllImport("shell32.dll")]
    public static extern bool IsUserAnAdmin();

    public const uint INPUT_MOUSE = 0;
    public const uint INPUT_KEYBOARD = 1;

    public const uint MOUSEEVENTF_LEFTDOWN = 0x0002;
    public const uint MOUSEEVENTF_LEFTUP = 0x0004;
    public const uint MOUSEEVENTF_RIGHTDOWN = 0x0008;
    public const uint MOUSEEVENTF_RIGHTUP = 0x0010;
    public const uint MOUSEEVENTF_MIDDLEDOWN = 0x0020;
    public const uint MOUSEEVENTF_MIDDLEUP = 0x0040;
    public const uint MOUSEEVENTF_WHEEL = 0x0800;
    public const uint MOUSEEVENTF_HWHEEL = 0x01000;

    public const uint KEYEVENTF_EXTENDEDKEY = 0x0001;
    public const uint KEYEVENTF_KEYUP = 0x0002;
    public const uint KEYEVENTF_UNICODE = 0x0004;

    public static void EnableDpiAwareness() {
        try {
            if (SetProcessDpiAwarenessContext(new IntPtr(-4))) return;
        } catch (Exception) { }
        try { SetProcessDPIAware(); } catch (Exception) { }
    }

    public static string Status() {
        bool admin = false;
        try { admin = IsUserAnAdmin(); } catch (Exception) { }
        bool interactive = Environment.UserInteractive;
        string text = "{\"helper\":\"bd-windows-input\",\"ok\":true,\"interactive\":";
        text += interactive ? "true" : "false";
        text += ",\"elevated\":";
        text += admin ? "true" : "false";
        text += "}";
        return text;
    }

    private static INPUT MouseInput(uint flags, int data) {
        INPUT input = new INPUT();
        input.type = INPUT_MOUSE;
        input.u.mi.dx = 0;
        input.u.mi.dy = 0;
        input.u.mi.mouseData = unchecked((uint)data);
        input.u.mi.dwFlags = flags;
        input.u.mi.time = 0;
        input.u.mi.dwExtraInfo = IntPtr.Zero;
        return input;
    }

    private static INPUT KeyInput(ushort vk, ushort scan, uint flags) {
        INPUT input = new INPUT();
        input.type = INPUT_KEYBOARD;
        input.u.ki.wVk = vk;
        input.u.ki.wScan = scan;
        input.u.ki.dwFlags = flags;
        input.u.ki.time = 0;
        input.u.ki.dwExtraInfo = IntPtr.Zero;
        return input;
    }

    private static bool SendInputs(INPUT[] inputs) {
        if (inputs == null || inputs.Length == 0) return true;
        uint sent = SendInput((uint)inputs.Length, inputs, Marshal.SizeOf(typeof(INPUT)));
        if (sent == (uint)inputs.Length) return true;
        if (inputs.Length == 1 && inputs[0].type == INPUT_MOUSE) {
            MOUSEINPUT m = inputs[0].u.mi;
            mouse_event(m.dwFlags, unchecked((uint)m.dx), unchecked((uint)m.dy), m.mouseData, UIntPtr.Zero);
            return true;
        }
        return false;
    }

    private static void ButtonFlags(string button, out uint down, out uint up) {
        string b = (button ?? "left").Trim().ToLowerInvariant();
        if (b == "right") {
            down = MOUSEEVENTF_RIGHTDOWN;
            up = MOUSEEVENTF_RIGHTUP;
        } else if (b == "middle") {
            down = MOUSEEVENTF_MIDDLEDOWN;
            up = MOUSEEVENTF_MIDDLEUP;
        } else {
            down = MOUSEEVENTF_LEFTDOWN;
            up = MOUSEEVENTF_LEFTUP;
        }
    }

    public static bool Move(int x, int y) {
        return SetCursorPos(x, y);
    }

    public static bool Click(int x, int y, string button, int count) {
        if (count < 1) count = 1;
        if (count > 3) count = 3;
        if (!SetCursorPos(x, y)) return false;
        Thread.Sleep(10);
        uint down, up;
        ButtonFlags(button, out down, out up);
        for (int i = 0; i < count; i++) {
            if (!SendInputs(new INPUT[] { MouseInput(down, 0) })) return false;
            Thread.Sleep(12);
            if (!SendInputs(new INPUT[] { MouseInput(up, 0) })) return false;
            if (i + 1 < count) Thread.Sleep(35);
        }
        return true;
    }

    public static bool Drag(int x1, int y1, int x2, int y2, string button, int durationMs) {
        if (durationMs < 0) durationMs = 0;
        if (durationMs > 3000) durationMs = 3000;
        uint down, up;
        ButtonFlags(button, out down, out up);
        if (!SetCursorPos(x1, y1)) return false;
        Thread.Sleep(12);
        if (!SendInputs(new INPUT[] { MouseInput(down, 0) })) return false;
        Thread.Sleep(15);
        int steps = durationMs / 15;
        if (steps < 8) steps = 8;
        if (steps > 60) steps = 60;
        int delay = durationMs > 0 ? durationMs / steps : 1;
        for (int i = 1; i <= steps; i++) {
            double t = (double)i / (double)steps;
            int px = (int)Math.Round(x1 + (x2 - x1) * t);
            int py = (int)Math.Round(y1 + (y2 - y1) * t);
            if (!SetCursorPos(px, py)) {
                SendInputs(new INPUT[] { MouseInput(up, 0) });
                return false;
            }
            if (delay > 0) Thread.Sleep(delay);
        }
        if (!SendInputs(new INPUT[] { MouseInput(up, 0) })) return false;
        Thread.Sleep(15);
        return true;
    }

    public static bool Scroll(int dx, int dy, int x, int y, bool havePosition) {
        if (havePosition) {
            if (!SetCursorPos(x, y)) return false;
            Thread.Sleep(10);
        }
        if (dy != 0) {
            int steps = (int)Math.Round(Math.Abs((double)dy));
            if (steps < 1) steps = 1;
            if (steps > 30) steps = 30;
            // Model: positive dy scrolls down. Windows wheel delta is positive up.
            int delta = dy > 0 ? -120 : 120;
            for (int i = 0; i < steps; i++) {
                if (!SendInputs(new INPUT[] { MouseInput(MOUSEEVENTF_WHEEL, delta) })) return false;
                Thread.Sleep(12);
            }
        }
        if (dx != 0) {
            int steps = (int)Math.Round(Math.Abs((double)dx));
            if (steps < 1) steps = 1;
            if (steps > 30) steps = 30;
            // Positive dx scrolls right; HWHEEL positive scrolls right.
            int delta = dx > 0 ? 120 : -120;
            for (int i = 0; i < steps; i++) {
                if (!SendInputs(new INPUT[] { MouseInput(MOUSEEVENTF_HWHEEL, delta) })) return false;
                Thread.Sleep(12);
            }
        }
        return true;
    }

    private static bool SendKeyEvent(ushort vk, bool keyUp, bool extended) {
        uint flags = 0;
        if (extended) flags |= KEYEVENTF_EXTENDEDKEY;
        if (keyUp) flags |= KEYEVENTF_KEYUP;
        return SendInputs(new INPUT[] { KeyInput(vk, 0, flags) });
    }

    private static bool SendKeyTap(ushort vk, bool extended) {
        if (!SendKeyEvent(vk, false, extended)) return false;
        Thread.Sleep(8);
        if (!SendKeyEvent(vk, true, extended)) return false;
        Thread.Sleep(8);
        return true;
    }

    public static bool TypeText(string text) {
        if (text == null) return false;
        for (int i = 0; i < text.Length; i++) {
            char c = text[i];
            if (c == '\r') {
                if (i + 1 < text.Length && text[i + 1] == '\n') continue;
                if (!SendKeyTap(0x0D, false)) return false;
                continue;
            }
            if (c == '\n') {
                if (!SendKeyTap(0x0D, false)) return false;
                continue;
            }
            if (c == '\t') {
                if (!SendKeyTap(0x09, false)) return false;
                continue;
            }
            if (!SendInputs(new INPUT[] { KeyInput(0, (ushort)c, KEYEVENTF_UNICODE) })) return false;
            Thread.Sleep(2);
            if (!SendInputs(new INPUT[] { KeyInput(0, (ushort)c, KEYEVENTF_UNICODE | KEYEVENTF_KEYUP) })) return false;
            Thread.Sleep(2);
        }
        return true;
    }

    private static bool IsExtendedKey(ushort vk) {
        switch (vk) {
            case 0x21: // PageUp
            case 0x22: // PageDown
            case 0x23: // End
            case 0x24: // Home
            case 0x25: // Left
            case 0x26: // Up
            case 0x27: // Right
            case 0x28: // Down
            case 0x2C: // PrintScreen
            case 0x2D: // Insert
            case 0x2E: // Delete
            case 0x5B: // Left Windows
            case 0x5C: // Right Windows
            case 0x5D: // Apps
            case 0x6F: // Divide
            case 0x90: // NumLock
            case 0xA3: // RightControl
            case 0xA5: // RightMenu
                return true;
            default:
                return false;
        }
    }

    private static ushort ModifierVk(string token) {
        string t = token.Trim().ToLowerInvariant();
        if (t == "ctrl" || t == "control" || t == "primary") return 0xA2; // LControl
        if (t == "shift") return 0xA0; // LShift
        if (t == "alt" || t == "option") return 0xA4; // LMenu
        if (t == "win" || t == "meta" || t == "cmd" || t == "command" || t == "super") return 0x5B; // LWin
        return 0;
    }

    private static bool KeyTokenVk(string token, out ushort vk, out bool needsShift) {
        vk = 0;
        needsShift = false;
        string t = token.Trim();
        if (t.Length == 0) return false;
        string low = t.ToLowerInvariant();
        if (t.Length == 1) {
            char c = t[0];
            if (c >= 'A' && c <= 'Z') {
                needsShift = true;
                vk = (ushort)c;
                return true;
            }
            if (c >= 'a' && c <= 'z') {
                vk = (ushort)Char.ToUpperInvariant(c);
                return true;
            }
            if (c >= '0' && c <= '9') {
                vk = (ushort)c;
                return true;
            }
            switch (c) {
                case '-': vk = 0xBD; return true;
                case '=': vk = 0xBB; return true;
                case ',': vk = 0xBC; return true;
                case '.': vk = 0xBE; return true;
                case '/': vk = 0xBF; return true;
                case '\\': vk = 0xDC; return true;
                case ';': vk = 0xBA; return true;
                case '\'': vk = 0xDE; return true;
                case '`': vk = 0xC0; return true;
                case '[': vk = 0xDB; return true;
                case ']': vk = 0xDD; return true;
                case ' ': vk = 0x20; return true;
                default: return false;
            }
        }
        if (low == "enter" || low == "return") { vk = 0x0D; return true; }
        if (low == "tab") { vk = 0x09; return true; }
        if (low == "space") { vk = 0x20; return true; }
        if (low == "esc" || low == "escape") { vk = 0x1B; return true; }
        if (low == "backspace") { vk = 0x08; return true; }
        if (low == "delete" || low == "del") { vk = 0x2E; return true; }
        if (low == "insert" || low == "ins") { vk = 0x2D; return true; }
        if (low == "home") { vk = 0x24; return true; }
        if (low == "end") { vk = 0x23; return true; }
        if (low == "pageup" || low == "pgup") { vk = 0x21; return true; }
        if (low == "pagedown" || low == "pgdn") { vk = 0x22; return true; }
        if (low == "left") { vk = 0x25; return true; }
        if (low == "up") { vk = 0x26; return true; }
        if (low == "right") { vk = 0x27; return true; }
        if (low == "down") { vk = 0x28; return true; }
        if (low == "minus") { vk = 0xBD; return true; }
        if (low == "equal") { vk = 0xBB; return true; }
        if (low == "plus") { vk = 0xBB; needsShift = true; return true; }
        if (low == "underscore") { vk = 0xBD; needsShift = true; return true; }
        if (low == "comma") { vk = 0xBC; return true; }
        if (low == "period" || low == "dot") { vk = 0xBE; return true; }
        if (low == "slash") { vk = 0xBF; return true; }
        if (low == "backslash") { vk = 0xDC; return true; }
        if (low == "semicolon") { vk = 0xBA; return true; }
        if (low == "apostrophe" || low == "quote") { vk = 0xDE; return true; }
        if (low == "grave" || low == "backtick") { vk = 0xC0; return true; }
        if (low == "leftbracket" || low == "bracketleft") { vk = 0xDB; return true; }
        if (low == "rightbracket" || low == "bracketright") { vk = 0xDD; return true; }
        if (low == "printscreen" || low == "prtsc") { vk = 0x2C; return true; }
        if (low == "pause") { vk = 0x13; return true; }
        if (low == "capslock") { vk = 0x14; return true; }
        if (low == "numlock") { vk = 0x90; return true; }
        if (low.Length >= 2 && low[0] == 'f') {
            int n = 0;
            if (Int32.TryParse(low.Substring(1), out n) && n >= 1 && n <= 24) {
                vk = (ushort)(0x70 + (n - 1));
                return true;
            }
        }
        return false;
    }

    public static bool SendChord(string combo) {
        if (combo == null) return false;
        string[] parts = combo.Split('+');
        ushort[] mods = new ushort[parts.Length];
        int modCount = 0;
        ushort keyVk = 0;
        bool haveKey = false;
        bool needsShift = false;
        for (int i = 0; i < parts.Length; i++) {
            string part = parts[i].Trim();
            if (part.Length == 0) continue;
            ushort mod = ModifierVk(part);
            if (mod != 0) {
                if (modCount < mods.Length) mods[modCount++] = mod;
                continue;
            }
            ushort vk;
            bool shift;
            if (!KeyTokenVk(part, out vk, out shift)) return false;
            if (haveKey) return false;
            keyVk = vk;
            needsShift = shift;
            haveKey = true;
        }
        if (!haveKey) return false;
        if (needsShift) {
            bool hasShift = false;
            for (int i = 0; i < modCount; i++) {
                if (mods[i] == 0xA0) hasShift = true;
            }
            if (!hasShift && modCount < mods.Length) mods[modCount++] = 0xA0;
        }
        if (modCount > 4) modCount = 4;
        for (int i = 0; i < modCount; i++) {
            if (!SendKeyEvent(mods[i], false, IsExtendedKey(mods[i]))) {
                for (int j = i - 1; j >= 0; j--) SendKeyEvent(mods[j], true, IsExtendedKey(mods[j]));
                return false;
            }
            Thread.Sleep(8);
        }
        bool ok = SendKeyEvent(keyVk, false, IsExtendedKey(keyVk));
        if (ok) {
            Thread.Sleep(10);
            ok = SendKeyEvent(keyVk, true, IsExtendedKey(keyVk));
        }
        Thread.Sleep(8);
        for (int i = modCount - 1; i >= 0; i--) {
            if (!SendKeyEvent(mods[i], true, IsExtendedKey(mods[i]))) ok = false;
            Thread.Sleep(6);
        }
        return ok;
    }
}
'@

function Fail([string]$message) {
    [Console]::Error.WriteLine("bd-windows-input: " + $message)
    exit 1
}

function Parse-IntArg([string]$text, [string]$label) {
    $value = 0
    $style = [System.Globalization.NumberStyles]::Integer
    $culture = [System.Globalization.CultureInfo]::InvariantCulture
    if (-not [int]::TryParse($text, $style, $culture, [ref]$value)) {
        Fail ("invalid " + $label + ": " + $text)
    }
    return $value
}

if ($args.Count -lt 1) {
    [Console]::Error.WriteLine('usage: bd-windows-input.ps1 status|move|click|drag|scroll|type|key ...')
    exit 2
}

$command = ([string]$args[0]).Trim().ToLowerInvariant()
$rest = @()
if ($args.Count -gt 1) { $rest = @($args[1..($args.Count - 1)]) }

if (-not ('BloodDriveWinInput' -as [type])) {
    try {
        Add-Type -TypeDefinition $source -Language CSharp
    } catch {
        Fail ("could not compile Win32 input bindings: " + $_.Exception.Message)
    }
}
try { [BloodDriveWinInput]::EnableDpiAwareness() } catch { }

if ($command -eq 'status') {
    [Console]::Out.WriteLine([BloodDriveWinInput]::Status())
    exit 0
}

if ($command -eq 'move') {
    if ($rest.Count -lt 2) { Fail 'move needs x y' }
    $x = Parse-IntArg ([string]$rest[0]) 'x'
    $y = Parse-IntArg ([string]$rest[1]) 'y'
    if (-not [BloodDriveWinInput]::Move($x, $y)) {
        Fail 'SetCursorPos failed (an interactive desktop session is required)'
    }
    exit 0
}

if ($command -eq 'click') {
    if ($rest.Count -lt 3) { Fail 'click needs x y left|right|middle [count]' }
    $x = Parse-IntArg ([string]$rest[0]) 'x'
    $y = Parse-IntArg ([string]$rest[1]) 'y'
    $button = ([string]$rest[2]).Trim().ToLowerInvariant()
    if ($button -ne 'left' -and $button -ne 'right' -and $button -ne 'middle') {
        Fail ("unknown button: " + $button)
    }
    $count = 1
    if ($rest.Count -ge 4) { $count = Parse-IntArg ([string]$rest[3]) 'count' }
    if (-not [BloodDriveWinInput]::Click($x, $y, $button, $count)) {
        Fail 'click failed (interactive desktop required; UIPI blocks elevated target windows)'
    }
    exit 0
}

if ($command -eq 'drag') {
    if ($rest.Count -lt 5) { Fail 'drag needs x1 y1 x2 y2 left|right|middle [duration_ms]' }
    $x1 = Parse-IntArg ([string]$rest[0]) 'x1'
    $y1 = Parse-IntArg ([string]$rest[1]) 'y1'
    $x2 = Parse-IntArg ([string]$rest[2]) 'x2'
    $y2 = Parse-IntArg ([string]$rest[3]) 'y2'
    $button = ([string]$rest[4]).Trim().ToLowerInvariant()
    if ($button -ne 'left' -and $button -ne 'right' -and $button -ne 'middle') {
        Fail ("unknown button: " + $button)
    }
    $duration = 350
    if ($rest.Count -ge 6) { $duration = Parse-IntArg ([string]$rest[5]) 'duration_ms' }
    if (-not [BloodDriveWinInput]::Drag($x1, $y1, $x2, $y2, $button, $duration)) {
        Fail 'drag failed (interactive desktop required; UIPI blocks elevated target windows)'
    }
    exit 0
}

if ($command -eq 'scroll') {
    if ($rest.Count -lt 2) { Fail 'scroll needs dx dy [x y]' }
    $dx = Parse-IntArg ([string]$rest[0]) 'dx'
    $dy = Parse-IntArg ([string]$rest[1]) 'dy'
    $havePos = $false
    $x = 0
    $y = 0
    if ($rest.Count -ge 4) {
        $x = Parse-IntArg ([string]$rest[2]) 'x'
        $y = Parse-IntArg ([string]$rest[3]) 'y'
        $havePos = $true
    } elseif ($rest.Count -ne 2) {
        Fail 'scroll needs dx dy or dx dy x y'
    }
    if (-not [BloodDriveWinInput]::Scroll($dx, $dy, $x, $y, $havePos)) {
        Fail 'scroll failed (interactive desktop required; UIPI blocks elevated target windows)'
    }
    exit 0
}

if ($command -eq 'type') {
    if ($rest.Count -lt 1) { Fail 'type needs text' }
    $text = [string]$rest[0]
    if ($text.Length -eq 0) { exit 0 }
    if (-not [BloodDriveWinInput]::TypeText($text)) {
        Fail 'type failed (interactive desktop required; UIPI blocks elevated target windows)'
    }
    exit 0
}

if ($command -eq 'key') {
    if ($rest.Count -lt 1) { Fail 'key needs a combo' }
    $combo = [string]$rest[0]
    if (-not [BloodDriveWinInput]::SendChord($combo)) {
        Fail ("key failed (unsupported key or combo, or interactive desktop/UIPI blocked input): " + $combo)
    }
    exit 0
}

Fail ("unknown command: " + $command)
