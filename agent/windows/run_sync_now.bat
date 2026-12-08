@echo off
rem Runs one SAT MART sync right now (double-click on the shop PC).
rem Uses the environment created by setup_sync.ps1.
cd /d "%~dp0.."
if not exist ".venv\Scripts\python.exe" (
  echo Run windows\setup_sync.ps1 first.
  pause
  exit /b 1
)
".venv\Scripts\python.exe" sync.py --once --log-file "logs\sync.log"
echo.
echo Finished. Full log: %cd%\logs\sync.log
pause
