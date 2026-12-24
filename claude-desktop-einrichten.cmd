@echo off
setlocal
cd /d "%~dp0"
echo ============================================
echo   Register Flugwerk in Claude Desktop
echo ============================================
echo.
where uv >nul 2>nul
if errorlevel 1 (
  echo [ERROR] uv not found. Double-click setup.cmd first.
  pause
  exit /b 1
)
uv run python -m flugwerk.connect claude-desktop %*
echo.
pause
