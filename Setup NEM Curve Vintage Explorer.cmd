@echo off
setlocal

pushd "%~dp0" >nul 2>&1
if errorlevel 1 goto :repository_error

set "SYSTEM_PYTHON="
where py >nul 2>&1
if errorlevel 1 goto :try_python_command
py -3 -c "import sys; raise SystemExit(0 if sys.version_info ^>= (3, 12) else 1)" >nul 2>&1
if errorlevel 1 goto :try_python_command
set "SYSTEM_PYTHON=py -3"
goto :python_ready

:try_python_command
where python >nul 2>&1
if errorlevel 1 goto :python_missing
python -c "import sys; raise SystemExit(0 if sys.version_info ^>= (3, 12) else 1)" >nul 2>&1
if errorlevel 1 goto :python_missing
set "SYSTEM_PYTHON=python"

:python_ready
if exist ".venv\Scripts\python.exe" goto :install_application

echo Creating the local Python environment...
%SYSTEM_PYTHON% -m venv .venv
if errorlevel 1 goto :setup_failed

:install_application
echo Installing NEM Curve Vintage Explorer and its runtime dependency...
".venv\Scripts\python.exe" -m pip install -e .
if errorlevel 1 goto :setup_failed

".venv\Scripts\python.exe" -c "import matplotlib, nem_curve_explorer, tkinter"
if errorlevel 1 goto :setup_failed

echo.
echo Setup is complete.
echo Double-click "Launch NEM Curve Vintage Explorer.cmd" to open the app.
echo.
pause
popd
exit /b 0

:python_missing
echo.
echo Python 3.12 or newer was not found.
echo Install a current 64-bit Python from https://www.python.org/downloads/windows/
echo Select the installer option that adds the Python launcher, then run setup again.
echo.
pause
popd
exit /b 1

:setup_failed
echo.
echo Setup did not finish. Review the error shown above, then run setup again.
echo Internet access is required the first time Matplotlib is installed.
echo.
pause
popd
exit /b 1

:repository_error
echo.
echo Windows could not open the folder containing this setup script.
echo.
pause
exit /b 1
