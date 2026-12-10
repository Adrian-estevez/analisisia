@echo off
chcp 65001 >nul
title Instalador Picks Futbol
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0instalar.ps1"
pause
