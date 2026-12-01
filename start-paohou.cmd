@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto ready
py -3.10 --version >nul 2>nul
if errorlevel 1 (
    python -m venv .venv
) else (
    py -3.10 -m venv .venv
)
if errorlevel 1 goto failed

:ready
".venv\Scripts\python.exe" -c "import streamlit; assert streamlit.__version__ == '1.65.0'" >nul 2>nul
if not errorlevel 1 goto run
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed

:run
".venv\Scripts\python.exe" -m streamlit run streamlit_app.py --server.address 127.0.0.1
if errorlevel 1 goto failed
exit /b 0

:failed
echo.
echo Failed to start Paohou. Check that Python 3.10 or newer is installed and the first install can reach PyPI.
pause
exit /b 1
