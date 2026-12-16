@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0bake-lighting.ps1" %*
pause
