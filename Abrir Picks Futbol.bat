@echo off
chcp 65001 >nul
title Picks Futbol
cd /d "%~dp0"
set PY=
where py >nul 2>nul && set PY=py -3
if not defined PY (where python >nul 2>nul && set PY=python)
if not defined PY goto nopy
%PY% -c "import curl_cffi" >nul 2>nul
if errorlevel 1 (
  echo Instalando curl_cffi ^(solo la primera vez^)...
  %PY% -m pip install --user --disable-pip-version-check curl_cffi
)
%PY% app.py
goto fin
:nopy
echo.
echo No encuentro Python. Instalalo desde https://www.python.org/downloads/
echo y marca la casilla "Add python.exe to PATH" durante la instalacion.
echo.
:fin
pause
