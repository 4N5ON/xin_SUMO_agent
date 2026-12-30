@echo off
setlocal
cd /d "%~dp0"
title SUMO Traffic Agent

set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo [ERROR] Virtual env python not found: %PY%
  echo Please run: python -m venv .venv
  echo Then run: .venv\Scripts\pip install -r requirements.txt
  pause
  exit /b 1
)

rem If port 8000 is already listening, platform is already running: just open browser and exit cleanly.
netstat -ano | findstr ":8000 " | findstr "LISTENING" >nul 2>nul
if not errorlevel 1 (
  echo [INFO] Platform is already running at http://127.0.0.1:8000
  start "" "http://127.0.0.1:8000"
  timeout /t 3 /nobreak >nul
  exit /b 0
)

set "SUMO_HOME=%~dp0runtime\sumo"
set "PATH=%SUMO_HOME%\bin;%PATH%"

echo ============================================================
echo   Traffic Agent (SUMO) starting...
echo   URL: http://127.0.0.1:8000
echo   SUMO_HOME: %SUMO_HOME%
echo   Browser will open automatically after server is ready.
echo   Close this window to stop the server.
echo ============================================================

set "PYW=%~dp0.venv\Scripts\pythonw.exe"
if exist "%PYW%" (
  start "" "%PYW%" "%~dp0backend\core\open_when_ready.py" "http://127.0.0.1:8000/" 40
) else (
  start /min "" "%PY%" "%~dp0backend\core\open_when_ready.py" "http://127.0.0.1:8000/" 40
)

"%PY%" -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
set "RC=%ERRORLEVEL%"
echo.
if not "%RC%"=="0" (
  echo [ERROR] Server exited abnormally with code %RC%. Please check messages above.
) else (
  echo [INFO] Server stopped.
)
pause
endlocal
