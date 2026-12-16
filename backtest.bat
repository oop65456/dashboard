@echo off
REM Phase 8: test the dashboard's rules on the price archive and show the scorecard.
cd /d "%~dp0"
".venv\Scripts\python.exe" backtest.py
pause
