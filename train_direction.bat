@echo off
REM Train and test the 4-hour direction model for forex and gold, then show its scorecard.
cd /d "%~dp0"
".venv\Scripts\python.exe" train_direction.py
pause
