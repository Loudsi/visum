@echo off
rem Visum Windows launcher: runs `py -3.12 -m visum` from the repository root.
rem PYTHONUTF8 ensures UTF-8 I/O. Exit codes are forwarded verbatim (0/2/3/4).
setlocal
set "PYTHONPATH=%~dp0..;%PYTHONPATH%"
set "PYTHONUTF8=1"
py -3.12 -m visum %*
exit /b %ERRORLEVEL%
