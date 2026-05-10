# start-obsidian-agent.ps1
#
# Hotkey-friendly wrapper for `obsidian-agent`. Defaults to --from-voice when
# called with no arguments; passes through whatever you give it otherwise.
#
# Why this exists: Windows hotkeys (PowerToys Keyboard Manager, .lnk shortcut
# keys) inherit a PATH snapshot from whenever the launching process started.
# That snapshot can predate your `pip install -e .` or `winget install
# Gyan.FFmpeg`, in which case `obsidian-agent` and `ffmpeg` won't be visible
# even though both are correctly installed. This script discovers each tool
# at runtime and prepends its directory to PATH for the child process.
#
# Usage:
#   & .\start-obsidian-agent.ps1                # equivalent to --from-voice
#   & .\start-obsidian-agent.ps1 "qué hay hoy?" # text query
#   & .\start-obsidian-agent.ps1 --list-tools   # any other CLI flag

$ErrorActionPreference = 'Stop'
Set-Location $env:USERPROFILE

# --- Personal config (uncomment and edit) -----------------------------------
# The agent has no built-in mic default. Set yours here, or pass --mic each
# time, or export OBSIDIAN_AGENT_MIC in your PowerShell profile.
# $env:OBSIDIAN_AGENT_MIC                  = 'Microphone (USB Audio)'
# $env:OBSIDIAN_AGENT_SYSTEM_PROMPT_FILE   = "$env:USERPROFILE\obsidian-agent-prompt.md"
# $env:OBSIDIAN_AGENT_WHISPER_PROMPT_FILE  = "$env:USERPROFILE\obsidian-agent-whisper-vocab.txt"

# --- ffmpeg (only needed for --from-voice / --list-mics) --------------------
# If ffmpeg isn't visible, find the winget-installed copy. Recursive glob
# survives version bumps (ffmpeg-8.1.1 → ffmpeg-8.2.0 → ...).
if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue)) {
    $ffmpegRoot = "$env:LOCALAPPDATA\Microsoft\WinGet\Packages\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe"
    if (Test-Path $ffmpegRoot) {
        $bin = Get-ChildItem -Path $ffmpegRoot -Filter ffmpeg.exe -Recurse -File -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($bin) { $env:PATH = "$($bin.DirectoryName);$env:PATH" }
    }
}

# --- obsidian-agent --------------------------------------------------------
# Try PATH first (works in fresh sessions), fall back to globbing every
# Python install under %LOCALAPPDATA%\Programs\Python\.
$agent = $null
$found = Get-Command obsidian-agent -ErrorAction SilentlyContinue
if ($found) {
    $agent = $found.Source
} else {
    $candidates = Get-ChildItem -Path "$env:LOCALAPPDATA\Programs\Python\Python*\Scripts\obsidian-agent.exe" -ErrorAction SilentlyContinue
    if ($candidates) { $agent = $candidates[-1].FullName }
}

if (-not $agent) {
    Write-Host "No encuentro obsidian-agent.exe." -ForegroundColor Red
    Write-Host "  Instalá el repo con:  pip install -e ."
    Write-Host "  o ajustá la ruta en este script."
    Read-Host "Enter para cerrar"
    exit 1
}

# Default to voice if no args were passed; otherwise pass through.
# `@()` is mandatory — PowerShell's if-expression unrolls a single-element
# $args to [string], and splatting a string doesn't pass it as a flag.
$cliArgs = @( if ($args.Count -gt 0) { $args } else { '--from-voice' } )

& $agent @cliArgs
$rc = $LASTEXITCODE

# Pause on any failure so the user can read the error before the window closes.
# Skip the pause on success so memos written via hotkey don't block the user.
if ($rc -ne 0) { Read-Host "Salida $rc. Enter para cerrar" }
exit $rc
