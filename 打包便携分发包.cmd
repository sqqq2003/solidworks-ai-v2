@echo off
setlocal EnableExtensions
chcp 65001 >nul
cd /d "%~dp0"

set "PY_CMD="
if exist "%USERPROFILE%\miniconda3\python.exe" set "PY_CMD=%USERPROFILE%\miniconda3\python.exe"
if not defined PY_CMD if exist "%LOCALAPPDATA%\Python\bin\python.exe" set "PY_CMD=%LOCALAPPDATA%\Python\bin\python.exe"
if not defined PY_CMD set "PY_CMD=python"

"%PY_CMD%" scripts\build_portable_bundle.py %*
if errorlevel 1 (
    echo.
    echo [失败] 打包便携分发包失败，请检查上方报错。
    if /I not "%~1"=="nopause" pause
    exit /b 1
)
echo.
echo [完成] 已在 runtime\ 目录生成干净的团队便携分发包 (.zip)。
if /I not "%~1"=="nopause" pause
