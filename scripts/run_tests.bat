@echo off
rem Runs the unit tests.
cd /d "%~dp0.."
python -m unittest discover -s tests -t . %*
if errorlevel 1 pause
