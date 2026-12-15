@echo off
echo ============================================
echo   Personal Whisper - Setup
echo ============================================
echo.

:: Check Python
python --version >nul 2>&1
if errorlevel 1 (
    echo ERROR: Python is not installed or not in PATH.
    echo Please install Python 3.10+ from https://python.org
    pause
    exit /b 1
)

echo [1/3] Creating virtual environment...
python -m venv venv
call venv\Scripts\activate.bat

echo [2/3] Installing dependencies...
pip install -r requirements.txt

echo [3/3] Setup complete!
echo.
echo ============================================
echo   To run Personal Whisper:
echo     venv\Scripts\activate.bat
echo     python run.py
echo.
echo   To build the .exe installer:
echo     venv\Scripts\activate.bat
echo     pip install pyinstaller
echo     python build.py
echo ============================================
pause
