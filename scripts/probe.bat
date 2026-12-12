@echo off
rem Read-only survey of a Square launch monitor on USB (Home Edition support).
rem Hit 2 or 3 shots while it watches the log. Keep the raw report private.
cd /d "%~dp0.."
.venv\Scripts\python.exe -m omni_vision probe --watch 120 %*
pause
