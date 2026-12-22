@echo off
REM Runs the test suite. Extra arguments go to pytest, e.g.:  run_tests.bat -q -k caption
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
    echo Run setup.bat first.
    exit /b 1
)
.venv\Scripts\python.exe -m pytest %*
endlocal
