@echo off
rem omni-vision with simulated Pureplay and square_impact: no Omni, no Pureplay needed.
cd /d "%~dp0.."
.venv\Scripts\python.exe -m omni_vision demo %*
pause
