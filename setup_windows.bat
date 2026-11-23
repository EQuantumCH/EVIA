@echo off
cd /d "%~dp0"
py -3.12 --version >nul 2>&1
if errorlevel 1 (
  echo Bitte Python 3.12 von python.org installieren, inklusive Python Launcher.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" py -3.12 -m venv .venv
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
  echo Installation fehlgeschlagen. Internetverbindung und Fehlermeldung pruefen.
  pause
  exit /b 1
)
echo Installation abgeschlossen. Danach start_windows.bat oeffnen.
pause
