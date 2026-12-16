@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
echo 正在启动个人知识库安装向导…
echo.
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1"
set "result=%errorlevel%"
if not "%result%"=="0" (
  echo.
  echo 安装未完成。请按上方提示处理后重新双击安装。
  echo 如需请人协助，请只提供失败步骤，遮住姓名、路径和密钥。
)
echo.
pause
exit /b %result%
