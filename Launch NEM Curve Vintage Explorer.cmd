@echo off
setlocal

set "APP_ROOT=%~dp0"
set "APP_PYTHON=%APP_ROOT%.venv\Scripts\python.exe"
set "APP_PYTHONW=%APP_ROOT%.venv\Scripts\pythonw.exe"
set "APP_CONFIG=%APP_ROOT%config.json"

if not exist "%APP_PYTHON%" goto :missing_environment
if not exist "%APP_PYTHONW%" goto :missing_environment
if not exist "%APP_CONFIG%" goto :missing_config

rem Check imports with the console interpreter so setup failures remain visible.
"%APP_PYTHON%" -c "import matplotlib, nem_curve_explorer, tkinter" >nul 2>&1
if errorlevel 1 goto :broken_environment

rem Use pythonw so the application does not leave a command window behind.
start "NEM Curve Vintage Explorer" /D "%APP_ROOT%" "%APP_PYTHONW%" -m nem_curve_explorer --config "%APP_CONFIG%" ui
if errorlevel 1 goto :launch_failed
exit /b 0

:missing_environment
echo.
echo NEM Curve Vintage Explorer is not set up yet.
echo Double-click "Setup NEM Curve Vintage Explorer.cmd" first.
echo.
pause
exit /b 1

:missing_config
echo.
echo The application configuration file is missing:
echo   %APP_CONFIG%
echo Restore config.json beside this launcher and try again.
echo.
pause
exit /b 1

:broken_environment
echo.
echo The application environment is incomplete or damaged.
echo Double-click "Setup NEM Curve Vintage Explorer.cmd" to repair it.
echo.
pause
exit /b 1

:launch_failed
echo.
echo Windows could not start NEM Curve Vintage Explorer.
echo Run this launcher from PowerShell to inspect the error, or run setup again.
echo.
pause
exit /b 1
