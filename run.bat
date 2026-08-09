@echo off
cd /d "%~dp0"

if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" "delete_non_sols_badges.py"
  exit /b 0
)

where pythonw >nul 2>&1
if %ERRORLEVEL%==0 (
  start "" pythonw "delete_non_sols_badges.py"
  exit /b 0
)

where python >nul 2>&1
if %ERRORLEVEL%==0 (
  start "" python "delete_non_sols_badges.py"
  exit /b 0
)

echo Python was not found. Install Python from https://www.python.org/downloads/
echo Make sure "Add python.exe to PATH" is checked during setup.
pause
exit /b 1
