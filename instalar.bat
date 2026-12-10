
@echo off
setlocal EnableExtensions
title HRM Open - Instalador

cd /d "%~dp0"

echo ==========================================
echo          INSTALADOR DE HRM OPEN
echo ==========================================
echo.

if not exist manage.py (
    echo ERROR: No se encuentra manage.py
    goto error
)

if not exist requirements.txt (
    echo ERROR: No se encuentra requirements.txt
    goto error
)

if not exist .env.example (
    echo ERROR: No se encuentra .env.example
    goto error
)

set "PYTHON=%~dp0venv\Scripts\python.exe"

echo [1/6] Verificando entorno virtual...

if exist "%PYTHON%" (
    "%PYTHON%" -c "import sys; sys.exit(0 if sys.version_info >= (3,12) else 1)" >nul 2>&1

    if errorlevel 1 (
        echo El entorno virtual existente no funciona o usa Python anterior a 3.12.
        echo Se conservara como respaldo.
        call :backup_venv
        if errorlevel 1 goto error
    ) else (
        echo Entorno virtual existente y compatible.
    )
)

if not exist "%PYTHON%" (
    echo.
    echo Buscando una instalacion de Python 3.12 o superior...

    set "PYBASE="

    where py >nul 2>&1
    if not errorlevel 1 (
        py -3.12 -c "import sys" >nul 2>&1
        if not errorlevel 1 set "PYBASE=py -3.12"
    )

    if not defined PYBASE (
        where python3.12.exe >nul 2>&1
        if not errorlevel 1 (
            python3.12.exe -c "import sys" >nul 2>&1
            if not errorlevel 1 set "PYBASE=python3.12.exe"
        )
    )

    if not defined PYBASE (
        where python >nul 2>&1
        if not errorlevel 1 (
            python -c "import sys; sys.exit(0 if sys.version_info >= (3,12) else 1)" >nul 2>&1
            if not errorlevel 1 set "PYBASE=python"
        )
    )

    if not defined PYBASE (
        echo ERROR: No se encontro Python 3.12 o superior.
        echo Instala Python desde python.org y volve a ejecutar.
        goto error
    )

    echo Python seleccionado: %PYBASE%

    echo.
    echo Creando entorno virtual...
    %PYBASE% -m venv venv

    if errorlevel 1 goto error
)

echo.
echo [2/6] Verificando version de Python...

"%PYTHON%" -c "import sys; print('Python', sys.version)"
if errorlevel 1 goto error

echo.
echo [3/6] Instalando dependencias...

"%PYTHON%" -m pip install --upgrade pip
if errorlevel 1 goto error

"%PYTHON%" -m pip install -r requirements.txt
if errorlevel 1 goto error

echo.
echo [4/6] Verificando configuracion...

if not exist .env (
    copy .env.example .env
    if errorlevel 1 goto error
    echo Archivo .env creado.
) else (
    echo Se conserva el archivo .env existente.
)

echo.
echo [5/6] Preparando base de datos...

"%PYTHON%" manage.py migrate
if errorlevel 1 goto error

echo.
echo [6/6] Verificando Django...

"%PYTHON%" manage.py check
if errorlevel 1 goto error

echo.
echo ==========================================
echo       INSTALACION COMPLETADA
echo ==========================================
echo.

set /p CREAR=Crear superusuario ahora? (S/N):

if /I "%CREAR%"=="S" (
    "%PYTHON%" manage.py createsuperuser
    if errorlevel 1 goto error
)

echo.
echo HRM Open esta instalado.
echo Ejecuta iniciar_localserver_hrm.bat para iniciar.
echo.
pause
exit /b 0


:backup_venv
set "BACKUP=venv_respaldo"
set /a NUM=1

:buscar_nombre
if exist "%BACKUP%" (
    set /a NUM+=1
    set "BACKUP=venv_respaldo_%NUM%"
    goto buscar_nombre
)

echo Conservando entorno anterior como %BACKUP%...
ren venv "%BACKUP%"
if errorlevel 1 exit /b 1
exit /b 0


:error
echo.
echo ==========================================
echo ERROR DURANTE LA INSTALACION
echo ==========================================
echo Revisa los mensajes anteriores.
echo No se eliminaron la base de datos ni los archivos .env.
echo.
pause
exit /b 1
