@echo off
setlocal
set "ROOT=%~dp0"
"%ROOT%.venv\Scripts\python.exe" -m kait_os_main.ai_manager_cli %*
exit /b %ERRORLEVEL%
