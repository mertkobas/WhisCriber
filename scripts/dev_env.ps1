# Dot-source in each new terminal:  . .\scripts\dev_env.ps1
# Keeps Python and the virtual environment outside OneDrive (see docs/M0_SETUP.md).
$env:UV_PYTHON_INSTALL_DIR = "$env:USERPROFILE\.whiscriber\python"
$env:UV_PROJECT_ENVIRONMENT = "$env:USERPROFILE\.whiscriber\venv"
$env:PYTHONIOENCODING = "utf-8"
Write-Host "WhisCriber dev environment: $env:UV_PROJECT_ENVIRONMENT"
