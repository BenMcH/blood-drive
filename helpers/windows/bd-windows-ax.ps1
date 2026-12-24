# bd-windows-ax.ps1 — UIAutomation tree dump helper for blood-drive (Windows).
#
# Invoked by blood-drive via PowerShell (never through a shell):
#   powershell.exe -NoLogo -NoProfile -NonInteractive -ExecutionPolicy Bypass `
#     -File bd-windows-ax.ps1 --max-depth 3
#
# Dumps the foreground window (or UIAutomation root if no foreground window)
# and its bounded-depth children as one JSON object:
#   {"name":..., "control_type":..., "bounding_rectangle":{"x":..,"y":..,
#    "width":..,"height":..}, "is_enabled":true, "children":[...]}
# Depth is clamped to 1..8; at most 2000 nodes are emitted. Best effort:
# requires an interactive desktop session and the .NET UIAutomation assemblies.
# Never logs environment variables or provider secrets.

$ErrorActionPreference = 'Stop'

function Fail([string]$message) {
    [Console]::Error.WriteLine("bd-windows-ax: " + $message)
    exit 1
}

$maxDepth = 3
$i = 0
while ($i -lt $args.Count) {
    $arg = [string]$args[$i]
    if ($arg -eq '--max-depth') {
        $i++
        if ($i -ge $args.Count) { Fail '--max-depth needs a value' }
        $parsed = 0
        $culture = [System.Globalization.CultureInfo]::InvariantCulture
        $style = [System.Globalization.NumberStyles]::Integer
        if (-not [int]::TryParse([string]$args[$i], $style, $culture, [ref]$parsed)) {
            Fail 'invalid --max-depth'
        }
        $maxDepth = $parsed
    } elseif ($arg -eq '--help' -or $arg -eq '-h') {
        [Console]::Out.WriteLine('usage: bd-windows-ax.ps1 [--max-depth N]')
        exit 0
    } elseif ($arg -match '^\d+$') {
        $maxDepth = [int]$arg
    } else {
        Fail ("unknown option: " + $arg)
    }
    $i++
}
if ($maxDepth -lt 1) { $maxDepth = 1 }
if ($maxDepth -gt 8) { $maxDepth = 8 }

try {
    Add-Type -AssemblyName UIAutomationClient
    Add-Type -AssemblyName UIAutomationTypes
    Add-Type -AssemblyName WindowsBase
} catch {
    Fail ("UIAutomation assemblies are unavailable: " + $_.Exception.Message)
}

if (-not ('BloodDriveWinAxNative' -as [type])) {
    try {
        Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class BloodDriveWinAxNative {
    [DllImport("user32.dll")]
    public static extern IntPtr GetForegroundWindow();
}
'@
    } catch { }
}

$culture = [System.Globalization.CultureInfo]::InvariantCulture
$script:nodeCount = 0
$script:maxNodes = 2000
$script:sb = New-Object System.Text.StringBuilder

function Append-JsonString([string]$text) {
    if ($null -eq $text) { $text = '' }
    [void]$script:sb.Append('"')
    foreach ($ch in $text.ToCharArray()) {
        $code = [int]$ch
        if ($ch -eq '"') { [void]$script:sb.Append('\"') }
        elseif ($ch -eq '\') { [void]$script:sb.Append('\\') }
        elseif ($ch -eq "`n") { [void]$script:sb.Append('\n') }
        elseif ($ch -eq "`r") { [void]$script:sb.Append('\r') }
        elseif ($ch -eq "`t") { [void]$script:sb.Append('\t') }
        elseif ($code -lt 32) {
            [void]$script:sb.Append('\u' + $code.ToString('x4', $culture))
        } else {
            [void]$script:sb.Append($ch)
        }
    }
    [void]$script:sb.Append('"')
}

function Append-Node($el, [int]$depth) {
    if ($null -eq $el -or $script:nodeCount -ge $script:maxNodes) {
        [void]$script:sb.Append('null')
        return
    }
    $script:nodeCount++
    $name = ''
    $controlType = ''
    $enabled = $false
    $hasRect = $false
    $bx = 0.0; $by = 0.0; $bw = 0.0; $bh = 0.0
    try {
        $cur = $el.Current
        if ($null -ne $cur) {
            if ($null -ne $cur.Name) { $name = [string]$cur.Name }
            $ct = $cur.ControlType
            if ($null -ne $ct) {
                $controlType = ([string]$ct.ProgrammaticName) -replace '^ControlType\.', ''
            }
            $enabled = [bool]$cur.IsEnabled
            $rect = $cur.BoundingRectangle
            $bx = [double]$rect.X
            $by = [double]$rect.Y
            $bw = [double]$rect.Width
            $bh = [double]$rect.Height
            $hasRect = $true
        }
    } catch { }

    [void]$script:sb.Append('{"name":')
    Append-JsonString $name
    [void]$script:sb.Append(',"control_type":')
    Append-JsonString $controlType
    [void]$script:sb.Append(',"bounding_rectangle":')
    if ($hasRect) {
        [void]$script:sb.Append('{"x":' + [Math]::Round($bx).ToString('0', $culture))
        [void]$script:sb.Append(',"y":' + [Math]::Round($by).ToString('0', $culture))
        [void]$script:sb.Append(',"width":' + [Math]::Round($bw).ToString('0', $culture))
        [void]$script:sb.Append(',"height":' + [Math]::Round($bh).ToString('0', $culture) + '}')
    } else {
        [void]$script:sb.Append('null')
    }
    [void]$script:sb.Append(',"is_enabled":')
    if ($enabled) { [void]$script:sb.Append('true') } else { [void]$script:sb.Append('false') }
    [void]$script:sb.Append(',"children":[')

    $emitted = 0
    if ($depth -lt $maxDepth -and $script:nodeCount -lt $script:maxNodes) {
        try {
            $walker = [System.Windows.Automation.TreeWalker]::ControlViewWalker
            $child = $walker.GetFirstChild($el)
            while ($null -ne $child -and $script:nodeCount -lt $script:maxNodes) {
                if ($emitted -gt 0) { [void]$script:sb.Append(',') }
                Append-Node $child ($depth + 1)
                $emitted++
                $next = $walker.GetNextSibling($child)
                if ($null -eq $next) { break }
                $child = $next
            }
        } catch { }
    }
    [void]$script:sb.Append(']}')
}

try {
    $root = $null
    try {
        $hwnd = [IntPtr]::Zero
        if ('BloodDriveWinAxNative' -as [type]) {
            $hwnd = [BloodDriveWinAxNative]::GetForegroundWindow()
        }
        if ($hwnd -ne [IntPtr]::Zero) {
            $root = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
        }
    } catch { $root = $null }
    if ($null -eq $root) {
        try { $root = [System.Windows.Automation.AutomationElement]::RootElement } catch { $root = $null }
    }
    if ($null -eq $root) {
        Fail 'could not read UIAutomation root (an interactive desktop session is required)'
    }
    $script:nodeCount = 0
    $script:sb.Length = 0
    Append-Node $root 0
    [Console]::Out.WriteLine($script:sb.ToString())
} catch {
    Fail ("UIAutomation dump failed: " + $_.Exception.Message + "; an interactive desktop session is required")
}
