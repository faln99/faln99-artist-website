@echo off
setlocal
cd /d "%~dp0"
echo ================================================================
echo FALN99 - VERIFY POSTGRESQL METADATA (READ ONLY)
echo ================================================================
set /p SOURCE=Masukkan path folder instalasi FALN99 lama: 
if "%SOURCE%"=="" (
  echo ERROR: Path sumber tidak boleh kosong.
  pause
  exit /b 2
)
if not exist ".venv\Scripts\python.exe" (
  py -3 -m venv .venv
  if errorlevel 1 (
    echo ERROR: Tidak dapat membuat virtual environment.
    pause
    exit /b 2
  )
)
.venv\Scripts\python.exe -m pip install -r requirements-cloud.txt
if errorlevel 1 (
  echo ERROR: Instalasi dependensi gagal.
  pause
  exit /b 2
)
.venv\Scripts\python.exe migrate_to_supabase.py --source "%SOURCE%" --dry-run
set RESULT=%ERRORLEVEL%
echo.
if not "%RESULT%"=="0" echo VERIFIKASI MENEMUKAN MASALAH. Periksa laporan di atas.
if "%RESULT%"=="0" echo Pemeriksaan baca-saja selesai. Tidak ada data yang diubah.
pause
exit /b %RESULT%
