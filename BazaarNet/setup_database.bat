@echo off
REM Creates the three BazaarNet databases, the app DB user and the admin account.
cd /d %~dp0
python tools\setup_database.py --user root
pause
