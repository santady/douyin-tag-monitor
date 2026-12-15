@echo off
setlocal
title Douyin Hashtag Console
cd /d "%~dp0"

rem The "python" in PATH is the Microsoft Store alias and opens the Store,
rem so always resolve a real interpreter by absolute path.
set "PY=%LOCALAPPDATA%\Programs\Python\Python313\python.exe"
if not exist "%PY%" set "PY=%USERPROFILE%\.workbuddy\binaries\python\versions\3.13.12\python.exe"
if not exist "%PY%" set "PY=python"

rem 已经有一个实例在跑（后台起的、或上次的窗口没关），就直接开页面。
rem 不然再双击会因为端口被占抛 traceback，看着像坏了。
rem --noproxy：万一系统里设了 http_proxy，本机请求会被绕去代理，探测就假失败。
curl -s --noproxy "*" -o NUL -m 1 http://127.0.0.1:8899/api/state
if not errorlevel 1 (
  echo Console is already running -- opening http://127.0.0.1:8899
  start "" http://127.0.0.1:8899
  timeout /t 2 >NUL
  exit /b 0
)

echo Interpreter: %PY%
echo Console:     http://127.0.0.1:8899
echo Close this window to stop the server.
echo.

"%PY%" server.py %*

echo.
echo Server stopped.
pause
