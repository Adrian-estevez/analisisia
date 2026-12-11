@echo off
chcp 65001 >nul
title Picks Futbol
cd /d "%~dp0"
set PY=
where py >nul 2>nul && set PY=py -3
if not defined PY (where python >nul 2>nul && set PY=python)
if not defined PY goto nopy
%PY% app.py
goto fin
:nopy
echo.
echo No encuentro Python. Ejecuta "Instalar Picks Futbol.bat" o instalalo desde https://www.python.org/downloads/
echo.
:fin
pause
