<#
.SYNOPSIS
    Release-calendar automated ETL runner for DAS_Request (BPS, BI, Kemenkeu).
    Follows official BPS/BI publication cadence:
      - Day 1-2 (12:30 WIB): Inflasi (Umum, Pangan, Transportasi) & NTP + BI/BIS
      - Day 5-6 Feb/May/Aug/Nov (13:00 WIB): PDB & TPT
      - Day 15-16 (14:00 WIB): Ekspor, Impor, Neraca Perdagangan, IBS, & APBN

.EXAMPLE
    .\scripts\run_scheduled_etl.ps1 -ScheduleMode auto
    .\scripts\run_scheduled_etl.ps1 -ScheduleMode full_refresh
    .\scripts\run_scheduled_etl.ps1 -RegisterTasks
#>
[CmdletBinding()]
param(
    [ValidateSet("auto", "daily_check", "inflasi_ntp", "pdb_tpt", "trade_sektor_riil", "full_refresh")]
    [string]$ScheduleMode = "auto",
    [int]$LookbackYears = 10,
    [switch]$RegisterTasks
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$PythonExe = (Get-Command python).Source
$LogDir = Join-Path $RepoRoot "logs"
if (-not (Test-Path $LogDir)) {
    New-Item -ItemType Directory -Path $LogDir -Force | Out-Null
}
$LogFile = Join-Path $LogDir "etl_schedule.jsonl"

if ($RegisterTasks) {
    $ScriptPath = (Resolve-Path $MyInvocation.MyCommand.Path).Path
    $tasks = @(
        @{
            Name = "DAS_Request_ETL_Inflasi_NTP"
            Schedule = "MONTHLY"
            Days = "1,2"
            Time = "12:30"
            Mode = "inflasi_ntp"
        },
        @{
            Name = "DAS_Request_ETL_PDB_TPT"
            Schedule = "MONTHLY"
            Months = "FEB,MAY,AUG,NOV"
            Days = "5,6"
            Time = "13:00"
            Mode = "pdb_tpt"
        },
        @{
            Name = "DAS_Request_ETL_Trade_RealSector"
            Schedule = "MONTHLY"
            Days = "16"
            Time = "14:00"
            Mode = "trade_sektor_riil"
        }
    )

    foreach ($t in $tasks) {
        $actionCmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File `"$ScriptPath`" -ScheduleMode $($t.Mode) -LookbackYears $LookbackYears"
        $schArgs = @("/Create", "/F", "/TN", $t.Name, "/SC", $t.Schedule, "/D", $t.Days, "/ST", $t.Time, "/TR", $actionCmd)
        if ($t.Months) {
            $schArgs += @("/M", $t.Months)
        }
        Write-Host "Registering Windows Scheduled Task: $($t.Name) ($($t.Time) WIB)"
        & schtasks.exe @schArgs
    }
    Write-Host "All scheduled tasks registered. View with: schtasks /Query /TN DAS_Request_ETL*"
    exit 0
}

$now = Get-Date
$effectiveMode = $ScheduleMode
if ($ScheduleMode -eq "auto") {
    $day = $now.Day
    $month = $now.Month
    if ($day -in 1, 2) {
        $effectiveMode = "inflasi_ntp"
    } elseif (($day -in 5, 6) -and ($month -in 2, 5, 8, 11)) {
        $effectiveMode = "pdb_tpt"
    } elseif ($day -in 15, 16) {
        $effectiveMode = "trade_sektor_riil"
    } else {
        $effectiveMode = "daily_check"
    }
}

$pyArgs = @((Join-Path $RepoRoot "main.py"), "--lookback-years", "$LookbackYears")
switch ($effectiveMode) {
    "daily_check"       { $pyArgs += @("--source", "all") }
    "inflasi_ntp"       { $pyArgs += @("--source", "all", "--refresh-recent") }
    "pdb_tpt"           { $pyArgs += @("--source", "bps", "--refresh-recent") }
    "trade_sektor_riil" { $pyArgs += @("--source", "all", "--refresh-recent") }
    "full_refresh"      { $pyArgs += @("--source", "all", "--refresh-raw") }
}

Write-Host "[$($now.ToString('yyyy-MM-dd HH:mm:ss'))] Running DAS_Request ETL (mode=$effectiveMode)..."
$sw = [System.Diagnostics.Stopwatch]::StartNew()
& $PythonExe @pyArgs
$exitCode = $LASTEXITCODE
$sw.Stop()

$entry = @{
    timestamp_local = $now.ToString("o")
    schedule_mode   = $effectiveMode
    lookback_years  = $LookbackYears
    duration_sec    = [Math]::Round($sw.Elapsed.TotalSeconds, 2)
    exit_code       = $exitCode
} | ConvertTo-Json -Compress
Add-Content -Path $LogFile -Value $entry -Encoding UTF8

if ($exitCode -ne 0) {
    throw "ETL failed with exit code $exitCode (mode=$effectiveMode)"
}
Write-Host "Scheduled ETL completed cleanly in $([Math]::Round($sw.Elapsed.TotalSeconds, 1))s."
