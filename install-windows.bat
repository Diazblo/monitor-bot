@echo off
setlocal

set "APP_DIR=%~dp0"
set "SERVICE_NAME=monitor-bot"
set "CONFIG_PATH=%USERPROFILE%\config.json"
set "LOG_DIR=%USERPROFILE%\data"

echo [1/3] Installing Python dependencies...
python -m pip install --upgrade pip
python -m pip install -r "%APP_DIR%requirements.txt"
if errorlevel 1 exit /b 1

echo [2/3] Checking for NSSM and Python...
where nssm >nul 2>&1
if errorlevel 1 (
    echo [ERROR] nssm not found in PATH.
    echo         Download NSSM from https://nssm.cc/download and add nssm.exe to PATH,
    echo         then re-run this script as Administrator.
    exit /b 1
)

for /f "delims=" %%i in ('where python') do (
    set "PYTHON_EXE=%%i"
    goto :found_python
)
:found_python
if not defined PYTHON_EXE (
    echo [ERROR] python not found in PATH.
    exit /b 1
)

if not exist "%LOG_DIR%" mkdir "%LOG_DIR%"

echo [3/3] Reinstalling Windows service "%SERVICE_NAME%"...
nssm stop "%SERVICE_NAME%" >nul 2>&1
nssm remove "%SERVICE_NAME%" confirm >nul 2>&1

nssm install "%SERVICE_NAME%" "%PYTHON_EXE%" "%APP_DIR%monitor-bot.py"
if errorlevel 1 exit /b 1
nssm set "%SERVICE_NAME%" AppDirectory "%USERPROFILE%"
nssm set "%SERVICE_NAME%" Start SERVICE_AUTO_START
nssm set "%SERVICE_NAME%" AppStdout "%LOG_DIR%\monitor-bot.log"
nssm set "%SERVICE_NAME%" AppStderr "%LOG_DIR%\monitor-bot-err.log"
nssm set "%SERVICE_NAME%" AppRotateFiles 1

findstr /C:"\"telegram_bot_token\": \"\"" "%CONFIG_PATH%" >nul 2>&1
if not exist "%CONFIG_PATH%" (
    echo.
    echo [WARN] %CONFIG_PATH% not found.
    echo        Run once from %USERPROFILE% to generate default config.json:
    echo          cd /d "%USERPROFILE%" ^&^& "%PYTHON_EXE%" "%APP_DIR%monitor-bot.py"
    echo        Then fill in telegram_bot_token and chat_id, and run:
    echo          nssm start %SERVICE_NAME%
) else if %errorlevel%==0 (
    echo.
    echo [WARN] telegram_bot_token is empty in %CONFIG_PATH%.
    echo        Fill in telegram_bot_token and chat_id, then run:
    echo          nssm start %SERVICE_NAME%
) else (
    nssm start "%SERVICE_NAME%"
    nssm status "%SERVICE_NAME%"
)
