@echo off
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0tests\start-ark-preview.ps1" -Port 8790 -OpenBrowser
if errorlevel 1 pause
