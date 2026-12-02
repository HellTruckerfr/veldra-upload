@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel%==0 (
  py -3 veldra_upload_gui.py %*
) else (
  python veldra_upload_gui.py %*
)
if errorlevel 1 pause
endlocal
