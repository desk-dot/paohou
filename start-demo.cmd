@echo off
setlocal
call "%~dp0start-paohou.cmd" --demo %*
exit /b %errorlevel%
