<#
.SYNOPSIS
    Safely mirror the DAS_Request repository (or processed datasets) to OneDrive
    without copying .git internals, virtual environments, or secret .env files.

.EXAMPLE
    .\scripts\sync_onedrive.ps1
    .\scripts\sync_onedrive.ps1 -ProcessedOnly
    .\scripts\sync_onedrive.ps1 -TargetDir "C:\Users\acer\OneDrive\Shared\DAS_Request"
#>
[CmdletBinding()]
param(
    [string]$TargetDir = "",
    [switch]$ProcessedOnly
)

$ErrorActionPreference = "Stop"

$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (-not $TargetDir) {
    $OneDriveRoot = if ($env:OneDrive) { $env:OneDrive } else { Join-Path $env:USERPROFILE "OneDrive" }
    if (-not (Test-Path $OneDriveRoot)) {
        throw "OneDrive folder not found at '$OneDriveRoot'. Pass -TargetDir explicitly."
    }
    $TargetDir = Join-Path $OneDriveRoot "DAS_Request"
}

if (-not (Test-Path $TargetDir)) {
    New-Item -ItemType Directory -Path $TargetDir -Force | Out-Null
}

function Invoke-SafeMirror {
    param(
        [string]$Source,
        [string]$Destination
    )
    $excludeDirs = @(".git", "__pycache__", ".venv", "venv", "env", ".pytest_cache", ".ipynb_checkpoints")
    $excludeFiles = @(".env", "*.env", "BPS_API_KEY.env", "*.db", "*.sqlite", "*.sqlite3", "*.tmp", "*.pyc", "*.pyo")

    $args = @(
        $Source,
        $Destination,
        "/MIR",
        "/R:2",
        "/W:2",
        "/NP",
        "/NFL",
        "/NDL",
        "/XD"
    ) + $excludeDirs + @("/XF") + $excludeFiles

    & robocopy @args | Out-Host
    if ($LASTEXITCODE -ge 8) {
        throw "robocopy failed with exit code $LASTEXITCODE"
    }
}

if ($ProcessedOnly) {
    Write-Host "Syncing processed datasets & docs -> $TargetDir"
    Invoke-SafeMirror -Source (Join-Path $RepoRoot "data\processed") -Destination (Join-Path $TargetDir "data\processed")
    Copy-Item -Path (Join-Path $RepoRoot "README.md") -Destination (Join-Path $TargetDir "README.md") -Force
} else {
    Write-Host "Syncing full clean project (excluding .git & secrets) -> $TargetDir"
    Invoke-SafeMirror -Source $RepoRoot -Destination $TargetDir
}

Write-Host "OneDrive sync completed cleanly: $TargetDir"
