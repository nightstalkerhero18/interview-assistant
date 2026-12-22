@echo off
REM Creates .venv and installs dependencies. Run once from the project folder.
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if %errorlevel%==0 (
    set "PY=py -3"
) else (
    set "PY=python"
)

%PY% -c "import sys; sys.exit(0 if sys.version_info >= (3, 11) else 1)"
if errorlevel 1 (
    echo Python 3.11 or newer is required. Install it from https://www.python.org/downloads/windows/
    exit /b 1
)

REM A .venv points to the Python it was made with (path in .venv\pyvenv.cfg). Copied from another
REM PC, or after Python was reinstalled or upgraded, it no longer starts: make a new one.
if exist .venv\Scripts\python.exe (
    .venv\Scripts\python.exe -c "import sys" >nul 2>nul
    if errorlevel 1 (
        echo The .venv folder does not work on this PC ^(copied from another PC, or Python was
        echo reinstalled^). Recreating it...
        rmdir /s /q .venv
    )
)

if not exist .venv\Scripts\python.exe (
    echo Creating virtual environment...
    %PY% -m venv .venv || exit /b 1
)

call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt || exit /b 1

if not exist .env (
    copy .env.example .env >nul
    echo Created .env from .env.example - add your OPENAI_API_KEY there or in the app's Settings.
)

echo.
echo Setup complete. Start the app with launch.bat
echo Try the offline demo first:  launch.bat --test-mode
endlocal
