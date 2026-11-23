@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo Zuerst setup_windows.bat ausfuehren.
  pause
  exit /b 1
)
echo Browser unter http://localhost:8501 oeffnen. Dieses Fenster offen lassen.
".venv\Scripts\python.exe" -m streamlit run app.py
pause
