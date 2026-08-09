@echo off
cd /d "%~dp0"

if exist ".venv\Scripts\pythonw.exe" (
  start "" ".venv\Scripts\pythonw.exe" "robux_spending_analyzer.py"
  exit /b 0
)

where pythonw >nul 2>&1
if %ERRORLEVEL%==0 (
  start "" pythonw "robux_spending_analyzer.py"
  exit /b 0
)

where python >nul 2>&1
if %ERRORLEVEL%==0 (
  start "" python "robux_spending_analyzer.py"
  exit /b 0
)

echo Python was not found. Install Python from https://www.python.org/downloads/
echo Make sure "Add python.exe to PATH" is checked during setup.
pause
exit /b 1
