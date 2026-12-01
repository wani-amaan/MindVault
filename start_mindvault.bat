@echo off
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [Error] .venv not found. Run: python -m venv .venv ^&^& .\.venv\Scripts\pip install -e ".[dev]"
    pause
    exit /b 1
)

if not exist "mindvault-ui\node_modules" (
    echo [Error] Frontend dependencies missing. Run: cd mindvault-ui ^&^& npm ci
    pause
    exit /b 1
)

echo Starting MindVault Backend on http://127.0.0.1:8765 ...
start "MindVault Backend" /min cmd /c ".venv\Scripts\python.exe -m src.backend.main"

timeout /t 2 /nobreak >nul

echo Starting MindVault Desktop App...
cd mindvault-ui
call npm run tauri dev

echo Stopping MindVault Backend...
taskkill /FI "WINDOWTITLE eq MindVault Backend*" /T /F >nul 2>&1
