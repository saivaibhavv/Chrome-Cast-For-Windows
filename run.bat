@echo off
rem Runs the app from source (use build.ps1 to make installers).
set "VENV=%LOCALAPPDATA%\ChromecastAudio\venv"
if not exist "%VENV%\Scripts\pythonw.exe" (
  python -m venv "%VENV%" && "%VENV%\Scripts\python.exe" -m pip install -r "%~dp0requirements.txt"
)
start "" "%VENV%\Scripts\pythonw.exe" "%~dp0app.py" %*
