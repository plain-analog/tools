<#
.SYNOPSIS
    One-click PlainAnalog Tools installer for Windows PowerShell 5.1+.
.DESCRIPTION
    Auto-detects whether it is running inside an extracted Core/Full Offline
    Bundle (offline install) or a Lite/Git checkout (online install), verifies
    SHA-256 digests, installs selected toolboxes + engines + skills + PDKs,
    writes <prefix>\env.ps1, and idempotently configures User PATH +
    PLAIN_ANALOG_HOME by default.
.EXAMPLE
    .\install.ps1
.EXAMPLE
    .\install.ps1 -Profile full
.EXAMPLE
    .\install.ps1 -Toolbox plain-core,remote-eda -Pdk none -NoPath -Prefix C:\plain-analog
.EXAMPLE
    .\install.ps1 -Mode offline -Bundle .\plainanalog-tools-0.1.0-windows-x86_64-core.zip
#>
[CmdletBinding()]
param(
    [ValidateSet("auto", "online", "offline")]
    [string]$Mode = "auto",

    [string]$Bundle = "",

    [ValidateSet("", "core", "minimal", "full")]
    [string]$Profile = "",

    [string[]]$Toolbox = @(),

    [string]$Pdk = "",

    [string]$Prefix = "",

    [string[]]$LocalBin = @(),

    [string[]]$LocalPdk = @(),

    [string[]]$LocalSkill = @(),

    [string[]]$SkillsTarget = @(),

    [string[]]$SkillsDir = @(),

    [switch]$NoSkills,

    [switch]$NoPath,

    [switch]$AddToUserPath,

    [switch]$DryRun,

    [switch]$Json
)

$ErrorActionPreference = "Stop"

function Resolve-PythonCommand {
    foreach ($candidate in @("python", "python3", "py")) {
        $cmd = Get-Command $candidate -ErrorAction SilentlyContinue
        if ($null -eq $cmd) { continue }
        $argsList = @()
        if ($candidate -eq "py") { $argsList += "-3" }
        $argsList += @("-c", "import sys; raise SystemExit(0 if sys.version_info >= (3, 9) else 1)")
        & $cmd.Source @argsList 2>$null
        if ($LASTEXITCODE -eq 0) {
            if ($candidate -eq "py") {
                return @{ Exe = $cmd.Source; PrefixArgs = @("-3") }
            }
            return @{ Exe = $cmd.Source; PrefixArgs = @() }
        }
    }
    throw "Python 3.9 or newer was not found on PATH. Install Python 3.10+ and retry."
}

$py = Resolve-PythonCommand
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$bootstrap = Join-Path $scriptDir "bootstrap.py"

if (-not (Test-Path $bootstrap)) {
    throw "bootstrap.py not found next to install.ps1 ($bootstrap)"
}

$resolvedPrefix = $Prefix
if ([string]::IsNullOrWhiteSpace($resolvedPrefix)) {
    if (-not [string]::IsNullOrWhiteSpace($env:PLAIN_ANALOG_HOME)) {
        $resolvedPrefix = $env:PLAIN_ANALOG_HOME
    } else {
        $resolvedPrefix = Join-Path $env:USERPROFILE ".plain-analog"
    }
}

$pyArgs = @()
$pyArgs += $py.PrefixArgs
$pyArgs += @($bootstrap, "install", "--mode", $Mode, "--prefix", $resolvedPrefix)

if (-not [string]::IsNullOrWhiteSpace($Profile)) {
    $pyArgs += @("--profile", $Profile)
}
foreach ($item in $Toolbox) {
    if (-not [string]::IsNullOrWhiteSpace($item)) {
        $pyArgs += @("--toolbox", $item)
    }
}
if (-not [string]::IsNullOrWhiteSpace($Bundle)) {
    $pyArgs += @("--bundle", $Bundle)
}
if (-not [string]::IsNullOrWhiteSpace($Pdk)) {
    $pyArgs += @("--pdk", $Pdk)
}
foreach ($item in $LocalBin) {
    if (-not [string]::IsNullOrWhiteSpace($item)) {
        $pyArgs += @("--local-bin", $item)
    }
}
foreach ($item in $LocalPdk) {
    if (-not [string]::IsNullOrWhiteSpace($item)) {
        $pyArgs += @("--local-pdk", $item)
    }
}
foreach ($item in $LocalSkill) {
    if (-not [string]::IsNullOrWhiteSpace($item)) {
        $pyArgs += @("--local-skill", $item)
    }
}
foreach ($item in $SkillsTarget) {
    if (-not [string]::IsNullOrWhiteSpace($item)) {
        $pyArgs += @("--skills-target", $item)
    }
}
foreach ($item in $SkillsDir) {
    if (-not [string]::IsNullOrWhiteSpace($item)) {
        $pyArgs += @("--skills-dir", $item)
    }
}
if ($NoSkills) {
    $pyArgs += "--no-skills"
}
if ($NoPath -and -not $AddToUserPath) {
    $pyArgs += "--no-path"
}
if ($DryRun) {
    $pyArgs += "--dry-run"
}
if ($Json) {
    $pyArgs += "--json"
}

& $py.Exe @pyArgs
exit $LASTEXITCODE
