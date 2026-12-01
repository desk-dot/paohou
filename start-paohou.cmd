@echo off
setlocal
pushd "%~dp0"
if errorlevel 1 goto no_directory

".venv\Scripts\python.exe" -c "import sys,pathlib; assert sys.version_info >= (3,10); assert pathlib.Path(sys.prefix).resolve() == pathlib.Path('.venv').resolve()" >nul 2>nul
if not errorlevel 1 goto existing_python
py -3 -c "import sys; assert sys.version_info >= (3,10)" >nul 2>nul
if not errorlevel 1 goto py_launcher
python -c "import sys; assert sys.version_info >= (3,10)" >nul 2>nul
if not errorlevel 1 goto system_python
echo Python 3.10 or newer was not found. Install Python and enable Add Python to PATH.
set "PAOHOU_EXIT=1"
goto finish

:existing_python
".venv\Scripts\python.exe" bootstrap.py %*
goto result
:py_launcher
py -3 bootstrap.py %*
goto result
:system_python
python bootstrap.py %*
:result
set "PAOHOU_EXIT=%errorlevel%"
:finish
popd
if "%PAOHOU_EXIT%"=="0" exit /b 0
echo Launch failed. Read the message above. Your run data stays in LOCALAPPDATA\Paohou.
if not "%PAOHOU_NO_PAUSE%"=="1" pause
exit /b %PAOHOU_EXIT%
:no_directory
echo Cannot open the program folder. Extract the complete ZIP before launching.
if not "%PAOHOU_NO_PAUSE%"=="1" pause
exit /b 1
