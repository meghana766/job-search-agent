@echo off
rem One-click runner: double-click to run the whole pipeline in a window.
rem The scheduled tasks don't use this file - they run "pythonw daily.py --log-file", hidden.
cd /d "%~dp0"
python daily.py >> run_console.log 2>&1
