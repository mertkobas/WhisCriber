@echo off
rem Double-click to open the WhisCriber review window (developer setup, see docs\M0_SETUP.md).
set "UV_PYTHON_INSTALL_DIR=%USERPROFILE%\.whiscriber\python"
set "UV_PROJECT_ENVIRONMENT=%USERPROFILE%\.whiscriber\venv"
set "PYTHONIOENCODING=utf-8"
cd /d "%~dp0"
echo Starting WhisCriber... (this window can stay minimised; closing it closes the app)
uv run --frozen whiscriber app
if errorlevel 1 pause
