@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" py -3 -m venv .venv
if errorlevel 1 goto :error
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :error
".venv\Scripts\python.exe" -m pip install -r requirements-cloud.txt
if errorlevel 1 goto :error
".venv\Scripts\python.exe" init_supabase_db.py
if errorlevel 1 goto :error
pause
exit /b 0
:error
echo.
echo Inisialisasi database gagal. Periksa SUPABASE_DB_URL pada .env.
pause
exit /b 1
