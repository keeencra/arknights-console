@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\pythonw.exe" (
  echo [Arknights Console] Virtual environment .venv not found.
  pause
  exit /b 1
)
start "" ".venv\Scripts\pythonw.exe" -m server.cli --demo --silent %*
