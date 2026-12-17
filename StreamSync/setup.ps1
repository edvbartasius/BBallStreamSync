# StreamSync setup: Python environment, mpv, and a check for VB-CABLE.
$ErrorActionPreference = 'Stop'
Set-Location $PSScriptRoot
if ($PSScriptRoot.Length -gt 110) {
    Write-Host "This folder's path is very long ($($PSScriptRoot.Length) characters). Windows' 260-character" -ForegroundColor Yellow
    Write-Host 'limit can break the audio library. Move the StreamSync folder somewhere short, e.g. C:\StreamSync.' -ForegroundColor Yellow
    if ((Read-Host 'Continue anyway? [y/N]') -ne 'y') { exit 1 }
}

Write-Host '== Python packages ==' -ForegroundColor Cyan
if (-not (Test-Path '.venv\Scripts\python.exe')) {
    if (Get-Command py -ErrorAction SilentlyContinue) { py -3 -m venv .venv } else { python -m venv .venv }
}
& .\.venv\Scripts\python.exe -m pip install --disable-pip-version-check -q -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }
Write-Host 'OK'

Write-Host '== mpv (video player) ==' -ForegroundColor Cyan
$mpvFound = & .\.venv\Scripts\python.exe -c "from video_player import find_mpv; print(find_mpv() or '')"
if ($mpvFound) {
    Write-Host "OK: $mpvFound"
} else {
    $a = Read-Host 'mpv is not installed. Install it now with winget (shinchiro.mpv)? [Y/n]'
    if ($a -ne 'n') {
        winget install --id shinchiro.mpv -e --accept-source-agreements --accept-package-agreements
    } else {
        Write-Host 'Skipped. VLC can be used instead, but then freezes are not followed automatically.'
    }
}

Write-Host '== VB-CABLE (virtual audio cable) ==' -ForegroundColor Cyan
$cable = & .\.venv\Scripts\python.exe -c "import sounddevice as sd; print(any('CABLE Output' in d['name'] for d in sd.query_devices()))"
if ($cable -eq 'True') {
    Write-Host 'OK: CABLE Output found'
} else {
    Write-Host 'NOT FOUND. Download VB-CABLE from https://vb-audio.com/Cable/ , unzip it,' -ForegroundColor Yellow
    Write-Host 'right-click VBCABLE_Setup_x64.exe > Run as administrator > Install Driver, then reboot.' -ForegroundColor Yellow
}

Write-Host ''
Write-Host 'Done. Start the app with StreamSync.bat' -ForegroundColor Green
