@echo off
REM Creates .venv and installs dependencies. Run once from the project folder.
setlocal
cd /d "%~dp0.."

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

if not exist .venv (
    echo Creating virtual environment...
    %PY% -m venv .venv || exit /b 1
)

call .venv\Scripts\activate.bat
python -m pip install --upgrade pip
python -m pip install -r requirements.txt || exit /b 1
python -m pip install pytest pytest-asyncio pyinstaller || exit /b 1

if not exist .env (
    copy .env.example .env >nul
    echo Created .env from .env.example - add your OPENAI_API_KEY there or in the app's Settings.
)

echo.
echo Setup complete. Start the app with scripts\run_app.bat
echo Try the offline demo first:  scripts\run_app.bat --test-mode
endlocal
