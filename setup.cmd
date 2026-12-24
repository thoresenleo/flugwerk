@echo off
setlocal
cd /d "%~dp0"
echo ============================================
echo   Flugwerk - Setup
echo ============================================
echo.

where git >nul 2>nul
if errorlevel 1 goto :no_git
echo [OK] Git found.

where uv >nul 2>nul
if errorlevel 1 goto :no_uv
echo [OK] uv found.

echo.
echo Setting up the Python environment (1-2 minutes the first time)...
uv sync
if errorlevel 1 goto :fail

if exist ".git" goto :git_done
echo.
echo Creating the Git project...
git init -b main
git config user.name >nul 2>nul || git config user.name "Flugwerk user"
git config user.email >nul 2>nul || git config user.email "flugwerk@localhost"
git add -A
git commit -q -m "Initial setup"
:git_done

echo.
uv run flugwerk doctor
if errorlevel 1 (
  echo.
  echo [NOTE] Not everything is ready yet. The ERROR lines above say what to do,
  echo           e.g. install the Blender extension import_3dm.
  echo           Then double-click setup.cmd again.
)
echo.
echo Done. Press any key to close this window.
pause >nul
exit /b 0

:no_git
echo [ERROR] Git is missing.
choice /M "Install Git now with winget"
if errorlevel 2 goto :end_hint
winget install --id Git.Git -e --source winget
goto :restart_hint

:no_uv
echo [ERROR] uv is missing (tool for Python environments).
choice /M "Install uv now with winget"
if errorlevel 2 goto :end_hint
winget install --id astral-sh.uv -e --source winget
goto :restart_hint

:restart_hint
echo.
echo Installation finished. Please close this window and double-click setup.cmd AGAIN.
echo (New programs are only known in a new window.)
pause >nul
exit /b 1

:end_hint
echo Without this program it cannot continue.
pause >nul
exit /b 1

:fail
echo [ERROR] Setup failed. Copy the text above and show it to your AI assistant.
pause >nul
exit /b 1
