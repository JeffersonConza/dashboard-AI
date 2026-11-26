@echo off
setlocal
cd /d "%~dp0"

:menu
cls
echo ====================================================
echo   Panel Uso de Tokens AI - Opciones de Windows
echo ====================================================
echo.
echo   [1] Crear acceso directo en el Escritorio
echo   [2] Activar inicio automatico en segundo plano
echo   [3] Desactivar inicio automatico de Windows
echo   [4] Salir
echo.
rem Vaciar antes de leer: con Enter vacio, set /p conserva el valor anterior
set "choice="
set /p choice=Elige una opcion (1-4): 

if "%choice%"=="1" (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\launch.ps1" -Action install-desktop
  echo.
  pause
  goto menu
)
if "%choice%"=="2" (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\launch.ps1" -Action install-startup
  echo.
  pause
  goto menu
)
if "%choice%"=="3" (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\launch.ps1" -Action uninstall-startup
  echo.
  pause
  goto menu
)
if "%choice%"=="4" exit /b 0

goto menu
