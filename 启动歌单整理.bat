@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

if not exist ".venv\Scripts\python.exe" (
    echo [Error] Virtual environment .venv not found. Please install dependencies first.
    pause
    exit /b 1
)

".venv\Scripts\python.exe" "scripts\launch_studio.py"
