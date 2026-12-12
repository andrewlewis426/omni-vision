@echo off
rem omni-vision in its own window (no console). Closing the window quits it.
rem Log: data\omni_vision.log
cd /d "%~dp0.."
start "" .venv\Scripts\pythonw.exe -m omni_vision run --window %*
