@echo off
REM Starts the BazaarNet application server and opens http://localhost:5000
cd /d %~dp0
python server.py --open
pause
