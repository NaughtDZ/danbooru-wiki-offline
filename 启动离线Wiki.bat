@echo off
chcp 936 >nul
title Danbooru Wiki 离线版
cd /d "%~dp0"

where python >nul 2>nul
if errorlevel 1 (
  echo [错误] 找不到 Python，请先安装 Python 3.8+ 并勾选 "Add to PATH"。
  pause
  exit /b 1
)

echo 正在启动本地 Wiki 服务...
python serve.py
echo.
echo 服务已停止。
pause
