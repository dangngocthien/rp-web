@echo off
cd /d "%~dp0"
if not exist config.json (
  echo Thieu config.json. Sao chep config.example.json thanh config.json roi dien api_key.
  pause
  exit /b 1
)
if not exist .venv\Scripts\python.exe python -m venv .venv
.venv\Scripts\python.exe -c "import flask, requests" 2>nul || .venv\Scripts\python.exe -m pip install -r requirements.txt
start "" /b cmd /c "timeout /t 3 >nul & start http://127.0.0.1:5000"
.venv\Scripts\python.exe app.py
pause
