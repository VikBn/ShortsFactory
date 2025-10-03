@echo off
setlocal
cd /d "C:\Users\Viktor\jokes-prompt"

REM 1) активируем venv (если имя другое — поправьте путь)
call ".\venv\Scripts\activate.bat"

REM 2) запускаем панель без лишнего шума
REM    Если хочешь без чёрного окна — см. вариант с pythonw ниже.
python tri_panel.py

REM 3) на всякий — пауза при ошибках
if errorlevel 1 (
  echo ---
  echo Панель завершилась с ошибкой (errorlevel %errorlevel%).
  echo Окно закроется через 15 секунд.
  timeout /t 15 >nul
)
endlocal
