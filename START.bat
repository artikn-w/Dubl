@echo off
setlocal
cd /d "%~dp0"
py -3 -c "import tkinter,sys; assert sys.version_info >= (3,10)" >nul 2>&1
if not errorlevel 1 (
  py -3 studio.py
  if errorlevel 1 pause
  exit /b
)
python -c "import tkinter,sys; assert sys.version_info >= (3,10)" >nul 2>&1
if errorlevel 1 (
  echo Install Python 3.10+ with Tcl/Tk from https://www.python.org/downloads/windows/
  echo Enable Add Python to PATH and run START.bat again.
  pause
  exit /b 1
)
python studio.py
if errorlevel 1 pause
