@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY_UI="
if exist "%~dp0runtime\pythonw.exe" set "PY_UI=%~dp0runtime\pythonw.exe"
if not defined PY_UI if exist "%USERPROFILE%\miniconda3\pythonw.exe" if exist "%USERPROFILE%\miniconda3\python.exe" (
    "%USERPROFILE%\miniconda3\python.exe" -X utf8 -c "import tkinter, openpyxl, pdfplumber" >nul 2>&1
    if not errorlevel 1 set "PY_UI=%USERPROFILE%\miniconda3\pythonw.exe"
)
if not defined PY_UI if exist "%LOCALAPPDATA%\Python\pythoncore-3.14-64\pythonw.exe" set "PY_UI=%LOCALAPPDATA%\Python\pythoncore-3.14-64\pythonw.exe"
if not defined PY_UI if exist "%LOCALAPPDATA%\Python\bin\pythonw.exe" set "PY_UI=%LOCALAPPDATA%\Python\bin\pythonw.exe"
if not defined PY_UI if exist "%USERPROFILE%\miniconda3\pythonw.exe" set "PY_UI=%USERPROFILE%\miniconda3\pythonw.exe"
if defined PY_UI (
    start "" "%PY_UI%" -X utf8 "%~dp0app.py"
    exit /b 0
)
where python >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python runtime not found.
    pause
    exit /b 1
)
python -X utf8 -c "import tkinter as tk; r=tk.Tk(); r.withdraw(); r.destroy()" >nul 2>&1
if errorlevel 1 (
    python -X utf8 "%~dp0work\portable_doctor.py"
    pause
    exit /b 1
)
where pythonw >nul 2>&1
if %errorlevel%==0 (
    start "" pythonw -X utf8 "%~dp0app.py"
    exit /b 0
)
python -X utf8 "%~dp0app.py"
