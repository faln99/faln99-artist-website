@echo off
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
    echo Membuat virtual environment FALN99...
    py -3 -m venv .venv
    if errorlevel 1 goto :error
)
call .venv\Scripts\activate.bat
python -m pip install --disable-pip-version-check -r requirements-cloud.txt
if errorlevel 1 goto :error
set "SOURCE=%~1"
if "%SOURCE%"=="" set /p SOURCE=Masukkan folder sumber instalasi lama FALN99: 
if "%SOURCE%"=="" goto :error
python verify_supabase_activation.py --source "%SOURCE%"
set "RESULT=%ERRORLEVEL%"
echo.
if "%RESULT%"=="0" (
    echo VERIFIKASI CLOUD FALN99 LULUS.
) else (
    echo VERIFIKASI BELUM LULUS. Jangan lanjutkan ke publikasi.
)
pause
exit /b %RESULT%
:error
echo Terjadi kesalahan. Periksa Python, dependensi, file .env, dan lokasi folder sumber.
pause
exit /b 1
