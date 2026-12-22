@echo off
REM Starts the assistant. Starting it again replaces the running copy.
REM Extra arguments are passed through, e.g.:
REM   launch.bat --test-mode      (simulated captions + offline answers)
REM   launch.bat --list-windows
REM   launch.bat --dump-uia
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
    echo Virtual environment missing. Run setup.bat first.
    exit /b 1
)
REM A .venv copied from another PC points to a Python path that does not exist here.
.venv\Scripts\python.exe -c "import sys" >nul 2>nul
if errorlevel 1 (
    echo The .venv folder does not work on this PC: it was copied from another PC, or Python
    echo was reinstalled. Run setup.bat once to recreate it.
    pause
    exit /b 1
)
REM pythonw = no console window; use python for the diagnostic commands that print output
echo %* | findstr /i /c:"--list-windows" /c:"--dump-uia" /c:"--self-test" >nul
if %errorlevel%==0 (
    .venv\Scripts\python.exe main.py %*
) else (
    start "" .venv\Scripts\pythonw.exe main.py %*
)
endlocal
