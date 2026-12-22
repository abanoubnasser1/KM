@echo off
title KM setup
if not exist "%~dp0install_km.ps1" (
  echo.
  echo   Extract the whole zip to a folder first, then run this file from there.
  echo.
  pause
  exit /b 1
)
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0install_km.ps1" %*
if errorlevel 1 pause
