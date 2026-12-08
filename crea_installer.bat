@echo off
rem Builds installer\Output\16Noni-<version>-setup.exe from dist\16Noni.
rem Needs Inno Setup 6 (https://jrsoftware.org/isinfo.php). Run crea_exe.bat first.
rem Releases on GitHub are built automatically: see .github\workflows\build.yml.
cd /d "%~dp0"
for /f %%v in ('python -c "import labels; print(labels.VERSION)"') do set VER=%%v
set ISCC=%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" set ISCC=%ProgramFiles%\Inno Setup 6\ISCC.exe
if not exist "%ISCC%" (
    echo Inno Setup 6 not found. Install it from https://jrsoftware.org/isinfo.php
    pause
    exit /b 1
)
"%ISCC%" /DAppVersion=%VER% installer\16Noni.iss
echo.
echo Done: installer\Output\16Noni-%VER%-setup.exe
pause
