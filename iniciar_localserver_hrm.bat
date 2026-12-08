@echo off
setlocal
title HRM Open - Servidor Local
color 0A

cd /d "%~dp0"

echo ==========================================
echo       HRM OPEN - SERVIDOR LOCAL
echo ==========================================
echo.

if not exist manage.py (
    echo ERROR: No se encuentra manage.py
    pause
    exit /b 1
)

if not exist venv\Scripts\python.exe (
    echo ERROR: No existe el entorno virtual.
    echo Ejecuta primero instalar.bat
    pause
    exit /b 1
)

echo Activando entorno virtual...
call venv\Scripts\activate.bat

echo.
echo Verificando configuracion de Django...
python manage.py check

if errorlevel 1 (
    echo.
    echo ERROR: Django detecto problemas.
    pause
    exit /b 1
)

echo.
echo ==========================================
echo HRM OPEN ESTA DISPONIBLE
echo ==========================================
echo.
echo Direccion: http://127.0.0.1:8000/
echo.
echo Para detener el servidor, presiona CTRL+C.
echo.

python manage.py runserver 127.0.0.1:8000

pause
