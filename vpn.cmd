@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>&1
if errorlevel 1 (
    python deploy.py %*
) else (
    py -3 deploy.py %*
)
set "result=%errorlevel%"
if "%~1"=="" pause
exit /b %result%
