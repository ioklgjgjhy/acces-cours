@echo off
rem Transcription des cours - lanceur Windows
rem Installe ce qu il faut au premier lancement, puis demarre le programme.
setlocal enabledelayedexpansion
chcp 65001 >nul 2>&1
title Transcription des cours
cd /d "%~dp0"

set "RACINE=%~dp0"
set "OUTILS=%RACINE%outils"
set "PROG=%RACINE%programme"
set "TRACE=%OUTILS%\demarrage.log"
if not exist "%OUTILS%" mkdir "%OUTILS%"

rem Tout reste sur ce disque : rien n est ecrit dans Windows.
set "UV_CACHE_DIR=%OUTILS%\cache"
set "UV_PYTHON_INSTALL_DIR=%OUTILS%\python"
set "UV_TOOL_DIR=%OUTILS%\tool"
set "HF_HOME=%OUTILS%\modeles"
set "XDG_CACHE_HOME=%OUTILS%\cache"

echo.
echo   Transcription des cours
echo   =======================
echo.

if not exist "%PROG%\transcrire.py" (
  echo   Le dossier "programme" est introuvable a cote de ce fichier.
  echo   Verifie que tout le dossier a bien ete copie.
  echo.
  pause
  exit /b 1
)

set "UV=%OUTILS%\uv.exe"
if not exist "%UV%" (
  echo   Premiere installation, quelques minutes...
  echo   ^(telechargement de Python et du moteur^)
  echo.
  powershell -NoProfile -ExecutionPolicy Bypass -Command ^
    "$ErrorActionPreference=Stop; $d=%OUTILS%; $z=Join-Path $d uv.zip;" ^
    "Invoke-WebRequest -Uri https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip -OutFile $z;" ^
    "Expand-Archive -Path $z -DestinationPath $d -Force; Remove-Item $z" >>"%TRACE%" 2>&1
  if not exist "%UV%" (
    echo   L installation a echoue. Verifie ta connexion Internet.
    echo   Details : outils\demarrage.log
    echo.
    pause
    exit /b 1
  )
)

echo   Demarrage...
echo.
"%UV%" run --python 3.12 --managed-python "%PROG%\transcrire.py" %*
set CODE=%ERRORLEVEL%
if not "%CODE%"=="0" (
  echo.
  echo   Le programme s est arrete ^(code %CODE%^).
  echo   Details : outils\demarrage.log et outils\journal.txt
  echo.
  pause
)
exit /b %CODE%
