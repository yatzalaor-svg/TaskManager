@echo off
powershell.exe -NoProfile -ExecutionPolicy Bypass -STA -File "%~dp0Create Signing Key.ps1"
if errorlevel 1 pause
