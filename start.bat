@echo off
rem QazTwin Lite: one-click start for Windows (creates .venv on first run).
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo Python 3.10+ is required: https://www.python.org/downloads/
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo First run: creating .venv and installing dependencies...
  python -m venv .venv || goto :fail
  ".venv\Scripts\python.exe" -m pip install -q -r requirements.txt || goto :fail
)
".venv\Scripts\python.exe" run.py
pause
exit /b 0

:fail
echo Setup failed. See the messages above.
pause
exit /b 1
