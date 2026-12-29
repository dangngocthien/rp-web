@echo off
cd /d "%~dp0"
if not exist config.json (
  echo Thieu config.json. Sao chep config.example.json thanh config.json roi dien api_key.
  pause
  exit /b 1
)
if not exist .venv\Scripts\python.exe python -m venv .venv
.venv\Scripts\python.exe -c "import flask, requests" 2>nul || .venv\Scripts\python.exe -m pip install -r requirements.txt
.venv\Scripts\python.exe -c "import app; app.init_db()"
echo.
echo Tren dien thoai (chung Wi-Fi) mo: http://IP:5000 voi IP la mot trong cac dia chi sau
ipconfig | findstr /c:"IPv4"
echo.
start "" /b cmd /c "timeout /t 3 >nul & start http://127.0.0.1:5000"
.venv\Scripts\python.exe -m flask --app app run --host 0.0.0.0 --port 5000
pause
