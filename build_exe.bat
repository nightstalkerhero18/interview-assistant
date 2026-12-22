@echo off
REM Runs the tests, then builds dist\MeetAIAssistant\MeetAIAssistant.exe (windowed, no console) and a ZIP.
REM Quit the app first: a running copy locks the files.
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
    echo Run setup.bat first.
    exit /b 1
)
call .venv\Scripts\activate.bat

echo Running tests...
python -m pytest -q || (echo Tests failed - fix them before building. & exit /b 1)

echo Building with PyInstaller...
python -m PyInstaller --noconfirm --clean MeetAIAssistant.spec || exit /b 1

copy /y .env.example dist\MeetAIAssistant\.env.example >nul
copy /y README.md dist\MeetAIAssistant\README.md >nul

powershell -NoProfile -Command "Compress-Archive -Path 'dist\MeetAIAssistant\*' -DestinationPath 'dist\MeetAIAssistant-win64.zip' -Force" || exit /b 1
echo.
echo Done: dist\MeetAIAssistant\MeetAIAssistant.exe
echo       dist\MeetAIAssistant-win64.zip
endlocal
