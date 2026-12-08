@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo Starting Paper RAG Studio Windows Installer...
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
if errorlevel 1 (
  echo.
  echo [ERROR] Installation failed. Please screenshot the messages above.
)
echo.
pause
