@echo off
rem KAIT one-line entry point for Windows.
rem
rem Why this wrapper exists: the PowerShell launcher is unsigned, and a repository
rem obtained as a ZIP carries Mark-of-the-Web, so the default RemoteSigned policy
rem refuses it with "not digitally signed" (reproduced 2026-12-12). A clone via
rem git does not carry that mark, but a downloaded ZIP does, and both must start.
rem Scoping the policy to this one process keeps the machine policy untouched.
setlocal
set "ROOT=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%ROOT%Start-KAIT.ps1" %*
exit /b %ERRORLEVEL%
