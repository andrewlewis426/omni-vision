@echo off
cd /d "%~dp0.."
.venv\Scripts\python.exe -m omni_vision check
pause
