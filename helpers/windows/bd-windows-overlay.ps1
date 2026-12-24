# bd-windows-overlay.ps1 — WPF click-through annotation overlay for blood-drive.
#
# Invoked by blood-drive via PowerShell (never through a shell), detached:
#   powershell.exe -NoLogo -NoProfile -NonInteractive -STA -ExecutionPolicy Bypass `
#     -File bd-windows-overlay.ps1 --linger-ms 4000 --file CMD.txt --pid-file PID.txt
#
# Same command format as helpers/bd-overlay.c (coordinates normalized 0..1000
# across the overlay window):
#   mark <x> <y> <color> [label]
#   arrow <x1> <y1> <x2> <y2> [color]
#   draw <color> <x1> <y1> <x2> <y2> ...
#   clear
#
# Uses a borderless transparent topmost WPF Window spanning the virtual screen,
# with WS_EX_TRANSPARENT/WS_EX_NOACTIVATE/WS_EX_TOOLWINDOW and
# IsHitTestVisible=false so clicks pass through. Writes its PID to --pid-file
# so blood-drive can stop only this helper (never all PowerShell processes).
# Best effort; unverified on real Windows hardware. Never logs environment
# variables or provider secrets.

$ErrorActionPreference = 'Stop'

function Fail([string]$message) {
    [Console]::Error.WriteLine("bd-windows-overlay: " + $message)
    exit 1
}

$lingerMs = 4000
$filePath = ''
$pidFile = ''
$inlineCmds = @()
$i = 0
while ($i -lt $args.Count) {
    $arg = [string]$args[$i]
    switch ($arg) {
        '--linger-ms' {
            $i++
            if ($i -ge $args.Count) { Fail '--linger-ms needs a value' }
            $parsed = 0
            $culture = [System.Globalization.CultureInfo]::InvariantCulture
            $style = [System.Globalization.NumberStyles]::Integer
            if (-not [int]::TryParse([string]$args[$i], $style, $culture, [ref]$parsed)) {
                Fail 'invalid --linger-ms'
            }
            $lingerMs = $parsed
        }
        '--file' {
            $i++
            if ($i -ge $args.Count) { Fail '--file needs a path' }
            $filePath = [string]$args[$i]
        }
        '--cmd' {
            $i++
            if ($i -ge $args.Count) { Fail '--cmd needs a value' }
            $inlineCmds += [string]$args[$i]
        }
        '--pid-file' {
            $i++
            if ($i -ge $args.Count) { Fail '--pid-file needs a path' }
            $pidFile = [string]$args[$i]
        }
        '--help' {
            [Console]::Out.WriteLine('usage: bd-windows-overlay.ps1 [--linger-ms N] [--file PATH] [--cmd LINE] [--pid-file PATH]')
            exit 0
        }
        default { Fail ("unknown option: " + $arg) }
    }
    $i++
}

Add-Type -AssemblyName PresentationFramework
Add-Type -AssemblyName PresentationCore
Add-Type -AssemblyName WindowsBase
Add-Type -AssemblyName System.Windows.Forms

if (-not ('BloodDriveWinOverlayNative' -as [type])) {
    try {
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class BloodDriveWinOverlayNative {
    [DllImport("user32.dll", SetLastError = true)]
    public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    [DllImport("user32.dll", SetLastError = true)]
    public static extern bool SetProcessDPIAware();
    [DllImport("user32.dll", SetLastError = true)]
    public static extern int GetWindowLong(IntPtr hWnd, int nIndex);
    [DllImport("user32.dll", SetLastError = true)]
    public static extern int SetWindowLong(IntPtr hWnd, int nIndex, int dwNewLong);
    [DllImport("user32.dll", SetLastError = true)]
    public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);
    public static void EnableDpiAwareness() {
        try {
            if (SetProcessDpiAwarenessContext(new IntPtr(-4))) return;
        } catch (Exception) { }
        try { SetProcessDPIAware(); } catch (Exception) { }
    }
}
'@
    } catch {
        Fail ("could not compile Win32 overlay bindings: " + $_.Exception.Message)
    }
}
try { [BloodDriveWinOverlayNative]::EnableDpiAwareness() } catch { }

$shapes = New-Object System.Collections.ArrayList
$culture = [System.Globalization.CultureInfo]::InvariantCulture

function Parse-Num([string]$text) {
    $value = 0.0
    if (-not [double]::TryParse($text, [System.Globalization.NumberStyles]::Float, $culture, [ref]$value)) {
        return $null
    }
    return $value
}

function Add-CmdLine([string]$line) {
    if ([string]::IsNullOrWhiteSpace($line)) { return }
    $t = $line.Trim()
    if ($t -match '^clear\b') {
        $shapes.Clear()
        return
    }
    $m = [regex]::Match($t, '^mark\s+(\S+)\s+(\S+)\s+(\S+)(?:\s+(.*))?$')
    if ($m.Success) {
        $x = Parse-Num $m.Groups[1].Value
        $y = Parse-Num $m.Groups[2].Value
        if ($null -eq $x -or $null -eq $y) { return }
        $label = ''
        if ($m.Groups[4].Success) { $label = $m.Groups[4].Value.Trim() }
        [void]$shapes.Add(@{
            type = 'mark';
            x = [double]$x;
            y = [double]$y;
            color = $m.Groups[3].Value;
            label = $label
        })
        return
    }
    $m = [regex]::Match($t, '^arrow\s+(\S+)\s+(\S+)\s+(\S+)\s+(\S+)(?:\s+(\S+))?')
    if ($m.Success) {
        $x1 = Parse-Num $m.Groups[1].Value
        $y1 = Parse-Num $m.Groups[2].Value
        $x2 = Parse-Num $m.Groups[3].Value
        $y2 = Parse-Num $m.Groups[4].Value
        if ($null -eq $x1 -or $null -eq $y1 -or $null -eq $x2 -or $null -eq $y2) { return }
        $color = 'blue'
        if ($m.Groups[5].Success -and $m.Groups[5].Value -ne '') { $color = $m.Groups[5].Value }
        [void]$shapes.Add(@{
            type = 'arrow';
            x = [double]$x1;
            y = [double]$y1;
            x2 = [double]$x2;
            y2 = [double]$y2;
            color = $color
        })
        return
    }
    $m = [regex]::Match($t, '^draw\s+(\S+)(.*)$')
    if ($m.Success) {
        $color = $m.Groups[1].Value
        $rest = $m.Groups[2].Value.Trim()
        if ($rest -eq '') { return }
        $parts = @($rest -split '\s+')
        if ($parts.Count -lt 4 -or ($parts.Count % 2) -ne 0) { return }
        $pts = New-Object System.Collections.ArrayList
        for ($k = 0; $k -lt $parts.Count; $k += 2) {
            $px = Parse-Num $parts[$k]
            $py = Parse-Num $parts[$k + 1]
            if ($null -eq $px -or $null -eq $py) { return }
            [void]$pts.Add(@([double]$px, [double]$py))
        }
        [void]$shapes.Add(@{ type = 'draw'; color = $color; points = $pts })
        return
    }
}

foreach ($c in $inlineCmds) { Add-CmdLine $c }
if ($filePath -ne '') {
    try {
        $text = [System.IO.File]::ReadAllText($filePath)
        foreach ($line in ($text -split "`r?`n")) { Add-CmdLine $line }
    } catch {
        Fail ("could not read command file: " + $_.Exception.Message)
    }
}

function Get-ColorBrush([string]$name) {
    $n = ''
    if ($null -ne $name) { $n = $name.Trim().ToLowerInvariant() }
    $r = 46; $g = 122; $b = 255
    if ($n -eq 'red') { $r = 255; $g = 59; $b = 48 }
    elseif ($n -eq 'green') { $r = 51; $g = 199; $b = 89 }
    elseif ($n -eq 'amber' -or $n -eq 'yellow' -or $n -eq 'orange') { $r = 255; $g = 158; $b = 10 }
    elseif ($n -eq 'white') { $r = 255; $g = 255; $b = 255 }
    elseif ($n -eq 'black') { $r = 0; $g = 0; $b = 0 }
    $brush = [System.Windows.Media.SolidColorBrush]::new(
        [System.Windows.Media.Color]::FromArgb(240, [byte]$r, [byte]$g, [byte]$b))
    $brush.Freeze()
    return $brush
}

$canvas = [System.Windows.Controls.Canvas]::new()
$canvas.Background = [System.Windows.Media.Brushes]::Transparent
$canvas.IsHitTestVisible = $false

function Render-Shapes {
    if ($null -eq $canvas) { return }
    $canvas.Children.Clear()
    $w = [double]$canvas.ActualWidth
    $h = [double]$canvas.ActualHeight
    if ($w -le 1.0 -or $h -le 1.0) { return }
    foreach ($s in $shapes) {
        $brush = Get-ColorBrush ([string]$s.color)
        if ($s.type -eq 'mark') {
            $px = [double]$s.x / 1000.0 * $w
            $py = [double]$s.y / 1000.0 * $h
            $radius = 28.0
            $ellipse = [System.Windows.Shapes.Ellipse]::new()
            $ellipse.Width = $radius * 2.0
            $ellipse.Height = $radius * 2.0
            $ellipse.Stroke = $brush
            $ellipse.StrokeThickness = 5.0
            $ellipse.Fill = [System.Windows.Media.Brushes]::Transparent
            [System.Windows.Controls.Canvas]::SetLeft($ellipse, $px - $radius)
            [System.Windows.Controls.Canvas]::SetTop($ellipse, $py - $radius)
            [void]$canvas.Children.Add($ellipse)
            $label = [string]$s.label
            if (-not [string]::IsNullOrEmpty($label)) {
                $tb = [System.Windows.Controls.TextBlock]::new()
                $tb.Text = $label
                $tb.Foreground = [System.Windows.Media.Brushes]::White
                $tb.Background = [System.Windows.Media.SolidColorBrush]::new(
                    [System.Windows.Media.Color]::FromArgb(210, [byte]13, [byte]18, [byte]26))
                $tb.FontWeight = [System.Windows.FontWeights]::Bold
                $tb.FontSize = 16.0
                $tb.Padding = [System.Windows.Thickness]::new(4.0, 2.0, 4.0, 2.0)
                $tb.Measure([System.Windows.Size]::new([double]::PositiveInfinity, [double]::PositiveInfinity))
                $tw = [double]$tb.DesiredSize.Width
                $tx = $px + $radius + 10.0
                if ($tx + $tw > $w) { $tx = [Math]::Max(2.0, $px - $radius - $tw - 10.0) }
                $ty = [Math]::Max(2.0, $py - 14.0)
                [System.Windows.Controls.Canvas]::SetLeft($tb, $tx)
                [System.Windows.Controls.Canvas]::SetTop($tb, $ty)
                [void]$canvas.Children.Add($tb)
            }
        } elseif ($s.type -eq 'arrow') {
            $x1 = [double]$s.x / 1000.0 * $w
            $y1 = [double]$s.y / 1000.0 * $h
            $x2 = [double]$s.x2 / 1000.0 * $w
            $y2 = [double]$s.y2 / 1000.0 * $h
            $line = [System.Windows.Shapes.Line]::new()
            $line.X1 = $x1; $line.Y1 = $y1; $line.X2 = $x2; $line.Y2 = $y2
            $line.Stroke = $brush
            $line.StrokeThickness = 5.0
            [void]$canvas.Children.Add($line)
            $ang = [Math]::Atan2($y2 - $y1, $x2 - $x1)
            $hl = 18.0
            foreach ($delta in @(-0.45, 0.45)) {
                $head = [System.Windows.Shapes.Line]::new()
                $head.X1 = $x2; $head.Y1 = $y2
                $head.X2 = $x2 - $hl * [Math]::Cos($ang + $delta)
                $head.Y2 = $y2 - $hl * [Math]::Sin($ang + $delta)
                $head.Stroke = $brush
                $head.StrokeThickness = 5.0
                [void]$canvas.Children.Add($head)
            }
        } elseif ($s.type -eq 'draw') {
            $pts = [System.Windows.Media.PointCollection]::new()
            foreach ($p in $s.points) {
                [void]$pts.Add([System.Windows.Point]::new(
                    ([double]$p[0] / 1000.0 * $w),
                    ([double]$p[1] / 1000.0 * $h)))
            }
            if ($pts.Count -ge 2) {
                $poly = [System.Windows.Shapes.Polyline]::new()
                $poly.Points = $pts
                $poly.Stroke = $brush
                $poly.StrokeThickness = 5.0
                $poly.StrokeLineJoin = [System.Windows.Media.PenLineJoin]::Round
                [void]$canvas.Children.Add($poly)
            }
        }
    }
}

try {
    $vs = [System.Windows.Forms.SystemInformation]::VirtualScreen
} catch {
    Fail ("could not read virtual screen bounds: " + $_.Exception.Message)
}
if ($vs.Width -le 0 -or $vs.Height -le 0) {
    Fail 'virtual screen bounds are empty (an interactive desktop session is required)'
}

$window = [System.Windows.Window]::new()
$window.WindowStyle = [System.Windows.WindowStyle]::None
$window.AllowsTransparency = $true
$window.Background = [System.Windows.Media.Brushes]::Transparent
$window.Topmost = $true
$window.ShowInTaskbar = $false
$window.ShowActivated = $false
$window.ResizeMode = [System.Windows.ResizeMode]::NoResize
$window.WindowStartupLocation = [System.Windows.WindowStartupLocation]::Manual
$window.IsHitTestVisible = $false
$window.Focusable = $false
$window.Content = $canvas
$window.Left = [double]$vs.Left
$window.Top = [double]$vs.Top
$window.Width = [double]$vs.Width
$window.Height = [double]$vs.Height

$window.Add_SourceInitialized({
    try {
        $interop = [System.Windows.Interop.WindowInteropHelper]::new($window)
        $hwnd = $interop.Handle
        if ($hwnd -ne [IntPtr]::Zero) {
            $GWL_EXSTYLE = -20
            $WS_EX_TRANSPARENT = 0x20
            $WS_EX_TOOLWINDOW = 0x80
            $WS_EX_LAYERED = 0x80000
            $WS_EX_NOACTIVATE = 0x08000000
            $ex = [BloodDriveWinOverlayNative]::GetWindowLong($hwnd, $GWL_EXSTYLE)
            $newEx = $ex -bor $WS_EX_TRANSPARENT -bor $WS_EX_TOOLWINDOW -bor $WS_EX_LAYERED -bor $WS_EX_NOACTIVATE
            [void][BloodDriveWinOverlayNative]::SetWindowLong($hwnd, $GWL_EXSTYLE, $newEx)
            $HWND_TOPMOST = [IntPtr](-1)
            $SWP_NOACTIVATE = 0x0010
            $SWP_SHOWWINDOW = 0x0040
            [void][BloodDriveWinOverlayNative]::SetWindowPos(
                $hwnd, $HWND_TOPMOST,
                [int]$vs.Left, [int]$vs.Top, [int]$vs.Width, [int]$vs.Height,
                ($SWP_NOACTIVATE -bor $SWP_SHOWWINDOW))
        }
    } catch { }
})
$canvas.Add_SizeChanged({ Render-Shapes })
$window.Add_ContentRendered({ Render-Shapes })

$wrotePid = $false
if ($pidFile -ne '') {
    try {
        $pidFull = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($pidFile)
        $pidDir = [System.IO.Path]::GetDirectoryName($pidFull)
        if ($pidDir -and -not [System.IO.Directory]::Exists($pidDir)) {
            [void][System.IO.Directory]::CreateDirectory($pidDir)
        }
        [System.IO.File]::WriteAllText($pidFull, [string]$PID)
        $wrotePid = $true
    } catch {
        Fail ("could not write pid file: " + $_.Exception.Message)
    }
}

try {
    if ($lingerMs -ge 0) {
        $timer = [System.Windows.Threading.DispatcherTimer]::new()
        $timer.Interval = [TimeSpan]::FromMilliseconds([Math]::Max(1, $lingerMs))
        $timer.Add_Tick({
            try { $timer.Stop() } catch { }
            try { $window.Close() } catch { }
        })
        $timer.Start()
    }
    [void]$window.ShowDialog()
} finally {
    if ($wrotePid) {
        try {
            $pidFull = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($pidFile)
            if ([System.IO.File]::Exists($pidFull)) {
                $existing = [System.IO.File]::ReadAllText($pidFull).Trim()
                if ($existing -eq [string]$PID) { [System.IO.File]::Delete($pidFull) }
            }
        } catch { }
    }
}
