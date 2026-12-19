@echo off
rem Drag video files or folders onto this file to make editor-compatible copies.
chcp 65001 >nul
set "PY=python"
where py >nul 2>nul && set "PY=py -3"
%PY% "%~dp0compatibility_encode.py" %*
echo.
pause
