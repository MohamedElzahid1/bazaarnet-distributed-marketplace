@echo off
REM Runs the component and system tests against test databases (bzt_*).
REM Set your MariaDB root password first:  set TEST_DB_PASSWORD=yourpassword
cd /d %~dp0
python -m pytest -v
pause
