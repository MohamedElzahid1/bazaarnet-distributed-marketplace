@echo off
REM Builds dist\BazaarNetServer.exe (a single executable that contains Python,
REM the server and the web client). config.ini must be next to the .exe.
cd /d %~dp0
pyinstaller --onefile --name BazaarNetServer --add-data "%~dp0web;web" server.py
copy /Y config.ini dist\config.ini
echo.
echo Executable created: dist\BazaarNetServer.exe
pause
