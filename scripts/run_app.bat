@echo off
REM Starts the assistant. Extra arguments are passed through, e.g.:
REM   run_app.bat --test-mode      (simulated captions + offline answers)
REM   run_app.bat --list-windows
REM   run_app.bat --dump-uia
setlocal
cd /d "%~dp0.."
if not exist .venv\Scripts\python.exe (
    echo Virtual environment missing. Run scripts\setup_windows.bat first.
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
