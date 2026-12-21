@echo off
cd /d "%~dp0"
rem Tryb diagnostyczny z oknem (najpierw uruchom raz start.bat)
.venv\Scripts\python.exe main.py
pause
