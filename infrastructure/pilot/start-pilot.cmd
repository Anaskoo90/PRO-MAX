@echo off
rem Double-click to start the GuildDesk pilot (Windows). Guide: docs\operations\local-pilot.ar.md
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0pilot.ps1" start
pause
