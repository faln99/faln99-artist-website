@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" py -3 -m venv .venv
if errorlevel 1 goto :error
".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :error
".venv\Scripts\python.exe" -m pip install -r requirements-cloud.txt
if errorlevel 1 goto :error

echo.
echo Folder sumber harus instalasi FALN99 lama yang menyimpan data sebenarnya.
echo Jangan pilih folder paket migrasi yang baru diekstrak.
echo.
set /p SOURCE_DIR=Masukkan path folder instalasi FALN99 lama: 
if "%SOURCE_DIR%"=="" goto :cancel

".venv\Scripts\python.exe" migrate_to_supabase.py --source "%SOURCE_DIR%" --dry-run
if errorlevel 1 goto :error

echo.
echo Periksa jumlah track, rilisan, koleksi, dan agregat analitik di atas.
echo Jika ringkasan sudah sesuai, jalankan lagi perintah berikut:
echo .venv\Scripts\python.exe migrate_to_supabase.py --source "%SOURCE_DIR%"
echo Proses akan meminta konfirmasi MIGRATE FALN99 dan membuat backup privat.
echo File lokal tidak dihapus atau diubah.
pause
exit /b 0

:cancel
echo Tidak ada folder sumber yang diberikan.
pause
exit /b 1
:error
echo.
echo Pemeriksaan/migrasi gagal. Periksa file .env dan koneksi database.
pause
exit /b 1
