@echo off
chcp 65001 >nul
REM KAIT AI OS Server Startup

echo ========================================
echo   KAIT AI OS Server
echo ========================================
echo.

REM Activate virtual environment
echo [1/2] Activating virtual environment...
call venv\Scripts\activate
if errorlevel 1 (
    echo [ERROR] Failed to activate venv
    pause
    exit /b 1
)

REM Enable auto-reload for better developer experience
set RELOAD=true

REM Start server
echo [2/2] Starting server...
echo.
echo   API Server: http://localhost:8000
echo   API Docs:   http://localhost:8000/docs
echo.
echo   Press Ctrl+C to stop
echo ========================================
echo.

python main.py

pause