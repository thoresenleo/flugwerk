@echo off
setlocal
cd /d "%~dp0"
echo ============================================
echo   Set up the Flugwerk button for Rhino
echo ============================================
echo.
where uv >nul 2>nul
if errorlevel 1 (
  echo [ERROR] uv not found. Double-click setup.cmd first.
  pause
  exit /b 1
)
uv run python -m flugwerk.knopf --macro
echo.
echo How to get the button into Rhino (guide: docs\RHINO-KNOPF.md):
echo   1. Right-click an empty spot of a toolbar - New Button
echo   2. For "Command (left mouse button)" paste the macro with Ctrl+V
echo   3. Enter "Flugwerk" as the text, OK
echo.
pause
