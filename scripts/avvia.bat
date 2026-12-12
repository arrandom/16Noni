@echo off
rem Runs 16Noni from source (installs the libraries the first time).
cd /d "%~dp0.."
python -c "import numpy, sounddevice, pedalboard" 2>nul || python -m pip install -r requirements.txt
start "" pythonw noni\main.py
