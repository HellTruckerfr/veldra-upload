@echo off
setlocal
set "VELDRA_NODE=%~dp0runtime\node.exe"
if not exist "%VELDRA_NODE%" set "VELDRA_NODE=%ProgramFiles%\nodejs\node.exe"
if not exist "%VELDRA_NODE%" set "VELDRA_NODE=node.exe"
"%VELDRA_NODE%" -e "process.exit(Number(process.versions.node.split('.')[0]) < 22 ? 1 : 0)" >nul 2>nul
if errorlevel 1 (
  echo Extrayez le ZIP portable en entier, puis ouvrez Lancer.cmd dans le dossier extrait.
  pause
  exit /b 1
)
"%VELDRA_NODE%" "%~dp0app.mjs" %*
set "VELDRA_EXIT=%ERRORLEVEL%"
if "%VELDRA_EXIT%"=="0" exit /b 0
pause
exit /b %VELDRA_EXIT%
