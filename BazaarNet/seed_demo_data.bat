@echo off
REM Adds demo users (password Demo@1234), items and purchases.
cd /d %~dp0
python tools\seed_demo.py
pause
