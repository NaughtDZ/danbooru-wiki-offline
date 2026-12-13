@echo off
chcp 936 >nul
title Danbooru Wiki 离线版
cd /d "%~dp0"

rem 优先使用项目内 .venv，避免污染全局 Python
set "PY=%~dp0.venv\Scripts\python.exe"
if exist "%PY%" goto run

where python >nul 2>nul
if errorlevel 1 (
  echo [错误] 找不到 Python。请先安装 Python 3.8+，或在项目目录执行：
  echo   uv venv --python 3.12 --seed .venv
  pause
  exit /b 1
)
set "PY=python"

:run
echo 正在启动本地 Wiki 服务...
"%PY%" serve.py
echo.
echo 服务已停止。
pause
