@echo off
rem The demo (simulated Omni and Pureplay) in its own window.
cd /d "%~dp0.."
start "" .venv\Scripts\pythonw.exe -m omni_vision demo --window %*
