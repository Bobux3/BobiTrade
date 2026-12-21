@echo off
cd /d "%~dp0"
set PY=python
where python >nul 2>nul || set PY=py
where %PY% >nul 2>nul || (echo Nie znaleziono Pythona. Zainstaluj go z python.org i zaznacz "Add python.exe to PATH". & pause & exit /b 1)
if not exist .venv\Scripts\pythonw.exe (
  echo Pierwsze uruchomienie: instaluje biblioteki, to potrwa chwile...
  %PY% -m venv .venv || (pause & exit /b 1)
  .venv\Scripts\python -m pip install --upgrade pip
  .venv\Scripts\python -m pip install -r requirements.txt || (pause & exit /b 1)
)
rem Bez czarnego okna: program siedzi jako ikonka obok zegara (bledy w price-checker.log)
start "" .venv\Scripts\pythonw.exe main.py
exit /b 0
