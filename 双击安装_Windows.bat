@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo 正在启动 个人rag知识库 Windows 一键部署向导...
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
if errorlevel 1 (
  echo.
  echo [提示] 安装过程中遇到报错，请截图以上信息方便排查。
)
echo.
pause
