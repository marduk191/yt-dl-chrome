# install.ps1 - register the yt-dlp Downloader native messaging host.
#
# Usage (PowerShell, from anywhere):
#   powershell -ExecutionPolicy Bypass -File install\install.ps1 [-ExtensionId abcdefg...]
#
# What it does:
#   1. Computes absolute paths from this script's location.
#   2. Finds the extension ID automatically from Chrome's profile
#      (Preferences / Secure Preferences), unless -ExtensionId is given.
#   3. Fills install\host_manifest.json with the absolute path of
#      host\host_entry.cmd and the extension ID.
#   4. Registers the manifest under
#      HKCU\Software\Google\Chrome\NativeMessagingHosts\com.ytdlp.downloader
#
# If no ID is found, load the extension first (chrome://extensions ->
# Developer mode -> Load unpacked -> extension/) and re-run, or pass
# -ExtensionId (shown on the extension's Details page).

param(
    [string]$ExtensionId = ""
)

$ErrorActionPreference = "Stop"

$installDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$rootDir    = Split-Path -Parent $installDir
$hostCmd    = Join-Path $rootDir "host\host_entry.cmd"
$manifest   = Join-Path $installDir "host_manifest.json"
$template   = Join-Path $installDir "host_manifest.example.json"

if (-not (Test-Path $hostCmd)) {
    throw "Host wrapper not found: $hostCmd"
}

# The manifest is machine-specific (absolute host path + extension ID), so the
# repo ships a template and this script writes the real one next to it.
if (-not (Test-Path $manifest)) {
    if (-not (Test-Path $template)) {
        throw "Manifest template not found: $template"
    }
    Copy-Item $template $manifest
    Write-Host "Created $manifest from the template."
}

# Auto-detect the extension ID: Chrome records unpacked extensions (absolute
# path + ID) in each profile's Preferences / Secure Preferences JSON.
function Find-ExtensionIds {
    $extDir = (Get-Item (Join-Path $rootDir "extension")).FullName.TrimEnd('\')
    $base = Join-Path $env:LOCALAPPDATA "Google\Chrome\User Data"
    if (-not (Test-Path $base)) { return @() }
    $found = New-Object System.Collections.Generic.HashSet[string]
    Get-ChildItem $base -Directory | ForEach-Object {
        foreach ($f in @("Secure Preferences", "Preferences")) {
            $p = Join-Path $_.FullName $f
            if (-not (Test-Path $p)) { continue }
            try { $d = Get-Content -Raw -Encoding UTF8 $p | ConvertFrom-Json } catch { continue }
            $settings = $d.extensions.settings
            if (-not $settings) { continue }
            foreach ($prop in $settings.PSObject.Properties) {
                $pth = $prop.Value.path
                if (-not $pth) { continue }
                $norm = ($pth -replace '/', '\').TrimEnd('\')
                if ($norm -ieq $extDir) { [void]$found.Add($prop.Name) }
            }
        }
    }
    return @($found)
}

if ($ExtensionId -eq "") {
    # @( ) wrapper: PowerShell unwraps a 1-element array return to a scalar,
    # and $string[0] is then the first CHARACTER of the ID.
    $found = @(Find-ExtensionIds)
    if ($found.Count -eq 1) {
        $ExtensionId = $found[0]
        Write-Host "Auto-detected extension ID from Chrome: $ExtensionId"
    } elseif ($found.Count -gt 1) {
        throw ("Multiple extension IDs point at this folder: {0}. Re-run with -ExtensionId <one of them>." -f ($found -join ", "))
    } else {
        Write-Warning ("Extension ID not found in Chrome's profile. Load the extension first " +
            "(chrome://extensions -> Developer mode -> Load unpacked -> {0}\extension), " +
            "then re-run, or pass -ExtensionId (shown on the extension's Details page)." -f $rootDir)
    }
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
