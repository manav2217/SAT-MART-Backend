# SAT MART sync agent - one-time setup on the shop PC (Windows 10/11).
#
# What it does:
#   1. Checks Python 3.10+ is installed.
#   2. Creates a private Python environment in agent\.venv and installs
#      requests + pyodbc (needed to read Turnover Center's SQL Server).
#   3. Checks config.json exists (copy config.toc.example.json and fill it in)
#      and lets only this Windows user (and administrators) read it.
#   4. Runs one dry run (reads Turnover Center, uploads nothing).
#   5. Registers a Windows scheduled task "SAT MART Sync" that runs every
#      5 minutes, even when nobody is logged in, and writes logs\sync.log.
#
# Run in PowerShell (as the shop PC's normal Windows user):
#   cd C:\path\to\agent
#   powershell -ExecutionPolicy Bypass -File windows\setup_sync.ps1
#
# Remove later with:  Unregister-ScheduledTask -TaskName "SAT MART Sync"

param(
  [int]$EveryMinutes = 5
)
$ErrorActionPreference = "Stop"
$AgentDir = Split-Path -Parent $PSScriptRoot
Set-Location $AgentDir

Write-Host "1/5 Checking Python..."
$py = Get-Command py -ErrorAction SilentlyContinue
if (-not $py) { $py = Get-Command python -ErrorAction SilentlyContinue }
if (-not $py) {
  throw "Python is not installed. Install Python 3.12 from python.org (tick 'Add python.exe to PATH') and run this again."
}
$ver = & $py.Source -c "import sys; print('%d.%d' % sys.version_info[:2])"
if ([version]$ver -lt [version]"3.10") { throw "Python $ver is too old. Install Python 3.12 from python.org." }

Write-Host "2/5 Creating the Python environment..."
if (-not (Test-Path ".venv")) { & $py.Source -m venv .venv }
$venvPy = Join-Path $AgentDir ".venv\Scripts\python.exe"
& $venvPy -m pip install --quiet --upgrade pip
& $venvPy -m pip install --quiet -r requirements.txt pyodbc

Write-Host "3/5 Checking config.json..."
if (-not (Test-Path "config.json")) {
  throw "config.json is missing. Copy config.toc.example.json to config.json and fill in the API address, the agent key and the SQL Server password."
}

# config.json holds the agent key and the SQL Server password: only this
# Windows user, SYSTEM and administrators may read it.
& icacls "config.json" /inheritance:r /grant:r "${env:USERNAME}:(M)" "SYSTEM:(F)" "*S-1-5-32-544:(F)" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "Could not restrict who can read config.json." }

Write-Host "4/5 Test run (reads Turnover Center, uploads nothing)..."
& $venvPy sync.py --dry-run
if ($LASTEXITCODE -ne 0) { throw "The test run failed. Fix the error above (usually the SQL Server connection) and run this again." }

Write-Host "    Checking the API address and the agent key..."
& $venvPy sync.py --check
if ($LASTEXITCODE -ne 0) { throw "The API check failed. Check api_url and api_key in config.json and run this again." }

Write-Host "5/5 Registering the scheduled task 'SAT MART Sync' (every $EveryMinutes minutes)..."
$log = Join-Path $AgentDir "logs\sync.log"
$action = New-ScheduledTaskAction -Execute $venvPy `
  -Argument "sync.py --once --log-file `"$log`"" -WorkingDirectory $AgentDir
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date).AddMinutes(1) `
  -RepetitionInterval (New-TimeSpan -Minutes $EveryMinutes)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries `
  -AllowStartIfOnBatteries -MultipleInstances IgnoreNew `
  -ExecutionTimeLimit (New-TimeSpan -Minutes 10)
Register-ScheduledTask -TaskName "SAT MART Sync" -Action $action -Trigger $trigger `
  -Settings $settings -Description "Copies items, prices and stock from Turnover Center to the SAT MART app" `
  -Force | Out-Null

Write-Host ""
Write-Host "Done. The sync runs every $EveryMinutes minutes."
Write-Host "Log file:      $log"
Write-Host "Run it now:    Start-ScheduledTask -TaskName 'SAT MART Sync'"
Write-Host "Check results: the dashboard's Sync page shows every run."
