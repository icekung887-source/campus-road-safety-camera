@echo off
rem สร้าง RoadSafetyCam.exe (โฟลเดอร์ dist\RoadSafetyCam) ต้องรัน install.bat ก่อน
cd /d "%~dp0"
call .venv\Scripts\activate
python -m pip install pyinstaller
python -m PyInstaller --noconfirm --clean --windowed --name RoadSafetyCam --icon ui\icon.ico ^
  --paths . ^
  --add-data "ui;ui" --add-data "*.py;." --add-data "config.yaml;." ^
  --hidden-import speed_detector --hidden-import report --hidden-import dashboard ^
  --hidden-import calibrate --hidden-import zones --hidden-import smoke --hidden-import clips ^
  --hidden-import capture --hidden-import rules --hidden-import storage --hidden-import notifier ^
  --hidden-import privacy --hidden-import speed_core ^
  --collect-all ultralytics --collect-all torchvision --collect-all streamlit --collect-all webview ^
  --copy-metadata streamlit --copy-metadata ultralytics --copy-metadata torch ^
  app.py
rem ไฟล์ที่ผู้ใช้แก้ได้ วางไว้ข้าง exe
copy /y config.yaml dist\RoadSafetyCam\
xcopy /e /i /y models dist\RoadSafetyCam\models
if exist yolov8n.pt copy /y yolov8n.pt dist\RoadSafetyCam\
mkdir dist\RoadSafetyCam\videos 2>nul
echo.
echo Done: dist\RoadSafetyCam\RoadSafetyCam.exe
pause
