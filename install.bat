@echo off
title Personal Whisper - Installer
color 0A
cd /d "%~dp0"

echo.
echo  ============================================================
echo   Personal Whisper - Installer
echo   Auto-installs Git, Python, the venv, and adds a desktop
echo   shortcut with a branded icon.
echo  ============================================================
echo.

REM ── Step 1: Git (so the launcher can auto-update) ──
echo  [1/5] Checking Git...
where git >nul 2>&1
if errorlevel 1 (
    echo        Installing Git via winget...
    winget install --id Git.Git -e --silent --accept-package-agreements --accept-source-agreements
    if errorlevel 1 (
        echo        [WARNING] Git install failed. Auto-update on launch will not work.
    ) else (
        set "PATH=%PATH%;C:\Program Files\Git\cmd;C:\Program Files\Git\bin"
        echo        [OK] Git installed.
    )
) else (
    echo        [OK] Git already on PATH.
)

REM ── Step 1b: Convert zip-extracted folder into a Git clone ──
where git >nul 2>&1
if not errorlevel 1 (
    if not exist ".git" (
        if exist "Start Personal Whisper.pyw" (
            echo        Converting this folder into a Git clone for auto-update...
            git init -b main --quiet
            git remote add origin https://github.com/saltybayflips-AI-Empire/personal-whisper.git >nul 2>nul
            echo        Fetching latest from GitHub ^(may open a browser to sign in^)...
            git fetch origin main --quiet
            if errorlevel 1 (
                echo        [WARNING] git fetch failed - auto-update won't work yet.
            ) else (
                git reset --hard origin/main --quiet
                git branch --set-upstream-to=origin/main main >nul 2>nul
                echo        [OK] Folder is now a Git clone - auto-update enabled.
            )
        )
    )
)

REM ── Step 2: Python ──
echo  [2/5] Checking Python...
REM `where python` is NOT enough. Windows ships a Microsoft Store stub at
REM %LocalAppData%\Microsoft\WindowsApps\python.exe that's on PATH by default
REM and redirects to the Store instead of being real Python. Running anything
REM through that stub prints "Python was not found, run without arguments..."
REM and exits. So we probe `python --version` and confirm the output starts
REM with "Python <digit>" — only then is it a real Python install.
set "PY_OK="
for /f "tokens=*" %%v in ('python --version 2^>^&1') do set "PY_VER=%%v"
echo %PY_VER% | findstr /R /B /C:"Python [0-9]" >nul 2>&1
if not errorlevel 1 set "PY_OK=1"

if not defined PY_OK (
    echo        Real Python not detected ^(may be the Microsoft Store stub^).
    echo        Installing Python 3.12 via winget...
    winget install --id Python.Python.3.12 -e --silent --accept-package-agreements --accept-source-agreements --scope machine
    if errorlevel 1 (
        echo        [ERROR] Python install failed. Install manually from https://python.org/downloads/
        pause
        exit /b 1
    )
    set "PATH=%PATH%;C:\Program Files\Python312;C:\Program Files\Python312\Scripts;%LocalAppData%\Programs\Python\Python312;%LocalAppData%\Programs\Python\Python312\Scripts"
    echo        [OK] Python installed.
) else (
    echo        [OK] Python already installed ^(%PY_VER%^).
)

REM ── Step 3: Local virtualenv with the heavy ML deps ──
REM Personal Whisper pulls in faster-whisper / ctranslate2 / Qt6 / numpy /
REM sounddevice / pynput / pyperclip / pyautogui — about 1.5 GB of wheels.
REM We install everything inside venv\ so the system Python stays clean.
echo  [3/6] Setting up the virtualenv ^(this can take 5-10 minutes on first install^)...
if not exist "venv\Scripts\python.exe" (
    python -m venv venv
    if errorlevel 1 (
        echo        [ERROR] venv creation failed.
        pause
        exit /b 1
    )
    echo        [OK] venv created.
) else (
    echo        [OK] venv already exists.
)
echo        Installing Python packages into venv...
"venv\Scripts\python.exe" -m pip install --upgrade pip --quiet
"venv\Scripts\python.exe" -m pip install -r requirements.txt --quiet
if errorlevel 1 (
    echo        [ERROR] pip install failed inside the venv.
    pause
    exit /b 1
)
echo        [OK] Python packages installed.

REM ── Step 4: GPU acceleration (auto, only if a capable NVIDIA GPU exists) ──
REM ensure_gpu_libs.py checks for an NVIDIA GPU and, if found, installs the
REM CUDA runtime libraries (~700 MB) so transcription runs ~6-10x faster on
REM the GPU. CPU-only machines skip this entirely and stay lean. Idempotent.
echo  [4/6] Checking for GPU acceleration...
"venv\Scripts\python.exe" ensure_gpu_libs.py

REM ── Step 5: Microphone access reminder ──
echo  [5/6] Microphone permissions...
echo        Personal Whisper needs microphone access to hear you.
echo        Open Settings -^> Privacy ^& security -^> Microphone and ensure
echo        "Let desktop apps access your microphone" is ON.

REM ── Step 6: Desktop shortcut ──
echo  [6/6] Creating desktop shortcut...
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0_create_shortcut.ps1" -BatPath "%~dp0Start Personal Whisper.bat" -IconPath "%~dp0icon.ico" -ShortcutName "Personal Whisper"
if errorlevel 1 (
    echo        [WARNING] Desktop shortcut creation failed.
) else (
    echo        [OK] Desktop shortcut placed.
)

echo.
echo  ============================================================
echo   Done. Double-click the Personal Whisper icon on your desktop
echo   and hold Ctrl+Space to dictate.
echo  ============================================================
echo.
echo  Tip: run add_to_startup.py once if you want the app to launch
echo       automatically when you log in to Windows.
echo.
pause
