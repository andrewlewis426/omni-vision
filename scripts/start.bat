@echo off
rem Start omni-vision on the sim PC (square_impact too, if launch_cmd is set in omni_vision.local.json).
cd /d "%~dp0.."
.venv\Scripts\python.exe -m omni_vision run %*
pause
