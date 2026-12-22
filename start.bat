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
rem Nowe biblioteki z aktualizacji (np. numpy dla Alt+F) doinstalowujemy, jesli ich brakuje
.venv\Scripts\python -c "import importlib.util as u, sys; sys.exit(0 if u.find_spec('numpy') and u.find_spec('winrt.windows.media.ocr') else 1)" 2>nul || (echo Instaluje nowe biblioteki... & .venv\Scripts\python -m pip install -q -r requirements.txt)
rem Bez czarnego okna: program siedzi jako ikonka obok zegara (bledy w price-checker.log)
start "" .venv\Scripts\pythonw.exe main.py
exit /b 0
