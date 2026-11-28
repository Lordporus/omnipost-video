@echo off
setlocal
set "REPO_DIR=%~dp0"
if exist "%REPO_DIR%.venv\Scripts\python.exe" (
    "%REPO_DIR%.venv\Scripts\python.exe" "%REPO_DIR%scripts\cli.py" %*
) else (
    python "%REPO_DIR%scripts\cli.py" %*
)
