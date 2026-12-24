# bd-windows-capture.ps1 — Windows screen capture helper for blood-drive.
#
# Invoked by blood-drive via PowerShell (never through a shell):
#   powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass `
#     -File bd-windows-capture.ps1 --out <path> [--region x,y,w,h] [--primary]
#
# Default capture is the full virtual screen (union of displays) using
# System.Windows.Forms.SystemInformation.VirtualScreen + Graphics.CopyFromScreen.
# --primary captures only Screen.PrimaryScreen, --region captures x,y,w,h pixels.
# Writes a PNG to --out and prints one JSON metadata line. Requires an
# interactive desktop session (not a service/Session 0) with System.Windows.Forms
# and System.Drawing available. Never logs environment variables or secrets.

$ErrorActionPreference = 'Stop'

function Fail([string]$message) {
    [Console]::Error.WriteLine("bd-windows-capture: " + $message)
    exit 1
}

$outPath = ''
$regionText = ''
$primary = $false
$i = 0
while ($i -lt $args.Count) {
    $arg = [string]$args[$i]
    switch ($arg) {
        '--out' {
            $i++
            if ($i -ge $args.Count) { Fail '--out needs a path' }
            $outPath = [string]$args[$i]
        }
        '--region' {
            $i++
            if ($i -ge $args.Count) { Fail '--region needs x,y,w,h' }
            $regionText = [string]$args[$i]
        }
        '--primary' { $primary = $true }
        '--help' {
            [Console]::Out.WriteLine('usage: bd-windows-capture.ps1 --out PATH [--region x,y,w,h] [--primary]')
            exit 0
        }
        default { Fail ("unknown option: " + $arg) }
    }
    $i++
}
if ([string]::IsNullOrWhiteSpace($outPath)) { Fail '--out PATH is required' }

Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

# Best-effort per-monitor DPI awareness so VirtualScreen bounds and
# CopyFromScreen use physical pixels instead of DPI-virtualized coordinates.
if (-not ('BloodDriveWinCaptureDpi' -as [type])) {
    try {
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class BloodDriveWinCaptureDpi {
    [DllImport("user32.dll", SetLastError = true)]
    public static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    [DllImport("user32.dll", SetLastError = true)]
    public static extern bool SetProcessDPIAware();
    public static void Enable() {
        try {
            if (SetProcessDpiAwarenessContext(new IntPtr(-4))) return;
        } catch (Exception) { }
        try { SetProcessDPIAware(); } catch (Exception) { }
    }
}
'@
    } catch { }
}
try {
    if ('BloodDriveWinCaptureDpi' -as [type]) { [BloodDriveWinCaptureDpi]::Enable() }
} catch { }

try {
    if ($regionText -ne '') {
        $parts = $regionText -split ','
        if ($parts.Count -ne 4) { Fail '--region must be x,y,w,h' }
        $x = 0; $y = 0; $w = 0; $h = 0
        $culture = [System.Globalization.CultureInfo]::InvariantCulture
        $style = [System.Globalization.NumberStyles]::Integer
        if (-not [int]::TryParse($parts[0].Trim(), $style, $culture, [ref]$x) -or
            -not [int]::TryParse($parts[1].Trim(), $style, $culture, [ref]$y) -or
            -not [int]::TryParse($parts[2].Trim(), $style, $culture, [ref]$w) -or
            -not [int]::TryParse($parts[3].Trim(), $style, $culture, [ref]$h)) {
            Fail 'invalid --region coordinates'
        }
        if ($w -le 0 -or $h -le 0) { Fail '--region width/height must be positive' }
        $bounds = [System.Drawing.Rectangle]::new($x, $y, $w, $h)
    } elseif ($primary) {
        $bounds = [System.Windows.Forms.Screen]::PrimaryScreen.Bounds
    } else {
        $bounds = [System.Windows.Forms.SystemInformation]::VirtualScreen
    }
    if ($bounds.Width -le 0 -or $bounds.Height -le 0) {
        Fail 'screen bounds are empty (an interactive desktop session is required)'
    }

    $fullOut = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($outPath)
    $dir = [System.IO.Path]::GetDirectoryName($fullOut)
    if ($dir -and -not [System.IO.Directory]::Exists($dir)) {
        [void][System.IO.Directory]::CreateDirectory($dir)
    }

    $bitmap = [System.Drawing.Bitmap]::new($bounds.Width, $bounds.Height, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
    try {
        $graphics = [System.Drawing.Graphics]::FromImage($bitmap)
        try {
            $graphics.CopyFromScreen(
                $bounds.X,
                $bounds.Y,
                0,
                0,
                [System.Drawing.Size]::new($bounds.Width, $bounds.Height),
                [System.Drawing.CopyPixelOperation]::SourceCopy)
        } finally {
            $graphics.Dispose()
        }
        $bitmap.Save($fullOut, [System.Drawing.Imaging.ImageFormat]::Png)
    } finally {
        $bitmap.Dispose()
    }

    $escapedPath = $fullOut.Replace('\', '\\').Replace('"', '\"')
    $json = '{"path":"' + $escapedPath + '","width":' + $bounds.Width + ',"height":' + $bounds.Height + ',"x":' + $bounds.X + ',"y":' + $bounds.Y + '}'
    [Console]::Out.WriteLine($json)
} catch {
    Fail ("capture failed: " + $_.Exception.Message + "; PowerShell with System.Windows.Forms/System.Drawing and an interactive desktop session are required")
}
