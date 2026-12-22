@echo off
REM Runs the tests and builds dist\MeetAIAssistant\MeetAIAssistant.exe plus a ZIP.
call "%~dp0scripts\build_exe.bat" %*
