# install.ps1 - register the yt-dlp Downloader native messaging host.
#
# Usage (PowerShell, from the repo root or anywhere):
#   powershell -ExecutionPolicy Bypass -File install\install.ps1 [-ExtensionId abcdefghijklmnopqrstuvwxyzabcdefg]
#
# What it does:
#   1. Computes absolute paths from this script's location.
#   2. Fills install\host_manifest.json with the absolute path of
#      host\host_entry.cmd (and the extension id, if given).
#   3. Registers the manifest under
#      HKCU\Software\Google\Chrome\NativeMessagingHosts\com.ytdlp.downloader
#
# -ExtensionId is optional but recommended: without it the manifest keeps
# the REPLACE_WITH_EXTENSION_ID placeholder and Chrome will refuse the
# connection until you fill it in (see README).

param(
    [string]$ExtensionId = ""
)

$ErrorActionPreference = "Stop"

$installDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$rootDir    = Split-Path -Parent $installDir
$hostCmd    = Join-Path $rootDir "host\host_entry.cmd"
$manifest   = Join-Path $installDir "host_manifest.json"

if (-not (Test-Path $hostCmd)) {
    throw "Host wrapper not found: $hostCmd"
}

# 1+2. Fill absolute host path (and extension id) into the manifest JSON.
$json = Get-Content -Raw $manifest | ConvertFrom-Json
$json.path = $hostCmd
if ($ExtensionId -ne "") {
    $json.allowed_origins = @("chrome-extension://$ExtensionId/")
}
# ConvertTo-Json escapes fine for Chrome; write UTF-8 without BOM.
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllText($manifest, ($json | ConvertTo-Json -Depth 5), $utf8NoBom)

# Sanity check: the file we just wrote must parse as JSON.
try {
    Get-Content -Raw $manifest | ConvertFrom-Json | Out-Null
} catch {
    throw "host_manifest.json is not valid JSON after rewriting: $_"
}

# 3. Register: HKCU key whose (default) value is the manifest path.
#    reg.exe /ve writes the true default value (Set-ItemProperty can't).
$regKey = "HKCU:\Software\Google\Chrome\NativeMessagingHosts\com.ytdlp.downloader"
New-Item -Path $regKey -Force | Out-Null
& reg.exe add "HKCU\Software\Google\Chrome\NativeMessagingHosts\com.ytdlp.downloader" `
    /ve /t REG_SZ /d $manifest /f | Out-Null
if ($LASTEXITCODE -ne 0) {
    throw "reg.exe failed with exit code $LASTEXITCODE"
}

Write-Host "Registered native messaging host:"
Write-Host "  manifest : $manifest"
Write-Host "  host     : $hostCmd"
if ($ExtensionId -ne "") {
    Write-Host "  origin   : chrome-extension://$ExtensionId/"
} else {
    Write-Host "  WARNING  : allowed_origins still has the REPLACE_WITH_EXTENSION_ID"
    Write-Host "             placeholder. Re-run with -ExtensionId or edit the JSON."
}
Write-Host "Done. Restart Chrome to pick up the registration."
