@echo off
rem Sets up on first use, then starts the app and opens it in the browser.
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe python -m venv .venv
if not exist .venv\Scripts\python.exe (
  echo Could not create .venv. Install Python 3.10 or newer from python.org, then run this again.
  pause
  exit /b 1
)
fc /b requirements.txt .venv\requirements.installed >nul 2>&1
if errorlevel 1 (
  .venv\Scripts\python.exe -m pip install --disable-pip-version-check -r requirements.txt
  if errorlevel 1 (
    echo The packages could not be installed. See the message above.
    pause
    exit /b 1
  )
  copy /y requirements.txt .venv\requirements.installed >nul
)
if not exist .env copy .env.example .env >nul
.venv\Scripts\python.exe -m pid_extract serve %*
