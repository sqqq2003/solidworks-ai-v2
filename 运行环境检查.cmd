@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PY_DOC="
if exist "%~dp0runtime\python.exe" set "PY_DOC=%~dp0runtime\python.exe"
if not defined PY_DOC if exist "%USERPROFILE%\miniconda3\python.exe" (
    "%USERPROFILE%\miniconda3\python.exe" -X utf8 -c "import tkinter, openpyxl, pdfplumber" >nul 2>&1
    if not errorlevel 1 set "PY_DOC=%USERPROFILE%\miniconda3\python.exe"
)
if not defined PY_DOC if exist "%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe" set "PY_DOC=%LOCALAPPDATA%\Python\pythoncore-3.14-64\python.exe"
if not defined PY_DOC if exist "%LOCALAPPDATA%\Python\bin\python.exe" set "PY_DOC=%LOCALAPPDATA%\Python\bin\python.exe"
if not defined PY_DOC if exist "%USERPROFILE%\miniconda3\python.exe" set "PY_DOC=%USERPROFILE%\miniconda3\python.exe"
if not defined PY_DOC set "PY_DOC=python"
"%PY_DOC%" -X utf8 "%~dp0work\portable_doctor.py"
set "DOC_RC=%errorlevel%"
if "%~1"=="" pause
exit /b %DOC_RC%
