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
call "%~dp0run_tests.bat"
if not %errorlevel%==0 (
    echo Tests failed - fix them before building.
    exit /b 1
)

echo Building with PyInstaller...
python -m PyInstaller --noconfirm --clean MeetAIAssistant.spec
if not %errorlevel%==0 exit /b 1

copy /y .env.example dist\MeetAIAssistant\.env.example >nul
copy /y README.md dist\MeetAIAssistant\README.md >nul

REM Another program (e.g. antivirus) can briefly lock the new files, so the ZIP is tried up to 5 times.
powershell -NoProfile -Command "$ErrorActionPreference = 'Stop'; foreach ($i in 1..5) { try { Compress-Archive -Path 'dist\MeetAIAssistant\*' -DestinationPath 'dist\MeetAIAssistant-win64.zip' -Force; exit 0 } catch { Write-Host ('ZIP attempt ' + $i + ' failed: ' + $_.Exception.Message); Start-Sleep -Seconds 5 } }; exit 1"
if not %errorlevel%==0 (
    echo The EXE was built, but the ZIP could not be created.
    exit /b 1
)
echo.
echo Done: dist\MeetAIAssistant\MeetAIAssistant.exe
echo       dist\MeetAIAssistant-win64.zip
endlocal
