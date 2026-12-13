@echo off
setlocal
cd /d "%~dp0"
echo ================================================================
echo FALN99 - SUPABASE MEDIA MIGRATION DRY-RUN
echo ================================================================
echo Script berjalan dalam mode dry-run. Tidak ada file yang diunggah.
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
.venv\Scripts\python.exe migrate_media_to_s3.py --source-data "%SOURCE%" --dry-run
set RESULT=%ERRORLEVEL%
echo.
if not "%RESULT%"=="0" echo DRY-RUN MENEMUKAN MASALAH ATAU KONFLIK. Jangan jalankan migrasi sebenarnya.
if "%RESULT%"=="0" echo Dry-run selesai. Tidak ada objek yang diunggah, ditimpa, atau dihapus.
pause
exit /b %RESULT%
