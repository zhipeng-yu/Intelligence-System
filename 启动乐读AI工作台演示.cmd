@echo off
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0tests\start-workbench-preview.ps1" -OpenBrowser
if errorlevel 1 pause
