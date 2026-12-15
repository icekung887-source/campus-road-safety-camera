@echo off
cd /d "%~dp0"
where python >nul 2>nul
if errorlevel 1 (
  echo Python not found. Install Python 3.12 from python.org and tick "Add python.exe to PATH", then run this again.
  pause
  exit /b 1
)
if not exist ".venv" python -m venv .venv
call .venv\Scripts\activate
python -m pip install -r requirements.txt
echo.
echo Done. Now double-click start_app.bat
pause
