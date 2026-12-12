@echo off
rem Builds the standalone app in dist\16Noni\16Noni.exe (in the project folder)
cd /d "%~dp0.."
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller --noconfirm --windowed --name 16Noni --paths noni --icon assets\16noni.ico --add-data "assets;assets" --collect-all pedalboard --collect-data sounddevice --collect-all soundcard noni\main.py
echo.
echo Done: dist\16Noni\16Noni.exe
pause
