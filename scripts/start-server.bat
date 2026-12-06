@echo off
rem Double-click to start the Mode A server (wraps start-server.ps1).
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0start-server.ps1" %*
if errorlevel 1 pause
