@echo off
TITLE Filterin Server Launcher

echo.
echo ==================================================
echo   Memulai Server Aplikasi Filterin (Flask)...
echo   Hosting di: http://0.0.0.0:5000
echo ==================================================
echo.

REM Menjalankan server web Flask menggunakan waitress yang aman
START "Filterin Web App (Flask)" cmd /k "waitress-serve --host=0.0.0.0 --port=5000 app:app"

echo.
echo ==================================================
echo   Memulai Bot Registrasi (Telegram)...
echo ==================================================
echo.

REM Menjalankan server Bot Telegram
START "Filterin Bot (Telegram)" cmd /k "python cobabot.py"

echo.
echo Kedua server sudah berjalan di jendela CMD terpisah.
echo Jangan tutup jendela CMD tersebut.
echo.