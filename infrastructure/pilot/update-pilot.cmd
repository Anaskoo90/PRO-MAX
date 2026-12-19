@echo off
rem Double-click to update the GuildDesk pilot (Windows): gets the latest code from GitHub, backs
rem up the data if the pilot is running, then starts the new version. Guide: docs\operations\local-pilot.ar.md
rem
rem "git pull" may change this very file, and cmd reads a running file line by line: so a copy
rem in the temp folder does the work.
if not "%~1"=="--copy" (
  copy /y "%~f0" "%TEMP%\guilddesk-update-pilot.cmd" >nul
  "%TEMP%\guilddesk-update-pilot.cmd" --copy "%~dp0"
)
set "PILOT=%~2"
cd /d "%PILOT%..\.."
echo Getting the latest GuildDesk from GitHub...
git pull --ff-only
if errorlevel 1 (
  echo.
  echo Could not update: "git pull" failed, and nothing was changed. If you edited files in this
  echo folder, undo those edits first, or send the message above for help.
  pause
  exit /b 1
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%PILOT%pilot.ps1" update
pause
