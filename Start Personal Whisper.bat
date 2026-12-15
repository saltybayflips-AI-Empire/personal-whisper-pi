@echo off
title Personal Whisper
cd /d "%~dp0"

REM ── Step 1: Pull updates from GitHub, with a 5-second timeout. ─────
REM
REM We want updates to flow automatically on every launch, BUT we cannot
REM block forever on git pull at logon time when the network isn't ready
REM (that was a real autostart-fail bug). cmd.exe doesn't have a native
REM timeout for arbitrary commands; PowerShell does. The Start-Process /
REM WaitForExit(5000) dance kills git if it hasn't finished in 5s, so a
REM slow / offline network skips the pull and we keep launching with the
REM version on disk. The next launch will pick up the update.
if exist ".git" (
    where git >nul 2>&1
    if not errorlevel 1 (
        powershell -NoProfile -ExecutionPolicy Bypass -Command "$p = Start-Process git -ArgumentList 'pull','--ff-only','--quiet' -NoNewWindow -PassThru -WorkingDirectory '%cd%'; if (-not $p.WaitForExit(5000)) { try { $p.Kill() } catch {} }" >nul 2>&1
    )
)

REM ── Step 2: Sync Python dependencies from requirements.txt. ────────
REM
REM Fast no-op when nothing changed (pip install of already-satisfied
REM packages takes <1s). The point of this step is to catch the case
REM where a new release added a Python dependency — e.g. when we added
REM `requests` for the AI cleanup feature, every existing user's
REM launcher broke on import because their venv didn't have it. With
REM this step, that class of bug self-heals: pip notices the new
REM requirement on the first launch after the pull and installs it
REM before the GUI tries to import it.
if exist "venv\Scripts\python.exe" (
    if exist "requirements.txt" (
        "venv\Scripts\python.exe" -m pip install -r requirements.txt --quiet --disable-pip-version-check >nul 2>&1
    )
)

REM ── Step 2b: GPU self-heal (background, never blocks launch). ──────
REM ensure_gpu_libs.py is an instant no-op when there's no NVIDIA GPU or
REM the CUDA libs are already installed. If a capable GPU is present but
REM the libs are missing (e.g. after a clean reinstall), it installs them
REM in the BACKGROUND so this launch isn't delayed — the GPU then kicks in
REM on the next launch. This is what makes GPU acceleration automatic for
REM new users / teammates / buyers with a good GPU.
if exist "venv\Scripts\python.exe" (
    if exist "ensure_gpu_libs.py" (
        start /B /MIN cmd /c "venv\Scripts\python.exe ensure_gpu_libs.py >nul 2>&1"
    )
)

REM ── Step 2c: Push scrubbed diagnostics (background, never blocks). ──
REM diag_sync.py pushes this machine's PRIVACY-SCRUBBED report (version,
REM device, settings, recent errors — dictation text/keys/passwords
REM redacted) to the repo's 'diagnostics' branch, so issues can be
REM assessed on request without copy-pasting logs or remoting in. Runs
REM detached + silent; any failure (no write access, offline) is a no-op
REM and cannot affect launch.
if exist "venv\Scripts\python.exe" (
    if exist "diag_sync.py" (
        start /B /MIN cmd /c "venv\Scripts\python.exe diag_sync.py >nul 2>&1"
    )
)

REM ── Step 3: Launch the GUI. ────────────────────────────────────────
REM
REM Spawns pythonw.exe (no console window) and exits immediately. The
REM coach script runs in a detached background process so a hung coach
REM never blocks the user.
if exist "venv\Scripts\pythonw.exe" (
    if exist "venv\Lib\site-packages\PyQt6\QtWidgets.pyd" (
        start "" "venv\Scripts\pythonw.exe" "Start Personal Whisper.pyw"

        REM Background maintenance: daily coach pass. Auto-applies
        REM high-confidence custom_words.json fixes. Bails fast if it
        REM has already run today, so repeat launches are cheap.
        start /B /MIN cmd /c "venv\Scripts\python.exe coach.py --auto-apply --quiet >nul 2>&1"

        exit /b 0
    )
)

REM ── Venv missing or broken — re-run install.bat ────────────────────
echo.
echo  Personal Whisper packages need to be installed (or reinstalled).
echo  Closing this window and running install.bat for you...
echo.
pause
start "" "%~dp0install.bat"
