@echo off
title PulseTube - YouTube Downloader
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Creating Python virtual environment...
    python -m venv .venv
    echo Installing dependencies...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)

echo.
echo Starting PulseTube on http://127.0.0.1:8000 ...
echo Other devices on the same Wi-Fi can open http://^<THIS-PC-IP^>:8000
echo Press Ctrl+C in this window to stop the server.
echo.

start "" "http://127.0.0.1:8000"
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 0.0.0.0 --port 8000
