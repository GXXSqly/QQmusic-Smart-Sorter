@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set PYTHONUTF8=1

if "%~1"=="--console" (
    if not exist ".venv\Scripts\python.exe" (
        echo [Error] Virtual environment .venv not found. Please install dependencies first.
        pause
        exit /b 1
    )
    ".venv\Scripts\python.exe" "scripts\launch_studio.py" --console
    exit /b %ERRORLEVEL%
)

if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" "scripts\launch_studio.py"
    exit /b 0
)

if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" "scripts\launch_studio.py" --console
    exit /b %ERRORLEVEL%
)

echo [Error] Virtual environment .venv not found. Please install dependencies first.
pause
exit /b 1
