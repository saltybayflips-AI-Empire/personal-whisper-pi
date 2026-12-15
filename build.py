"""
Build script for Personal Whisper.
Creates a standalone .exe installer using PyInstaller.

Usage:
    python build.py

This will produce:
    dist/PersonalWhisper/PersonalWhisper.exe  (standalone app)
"""

import subprocess
import sys
import os

APP_NAME = "PersonalWhisper"
ENTRY_POINT = "run.py"
ICON_PATH = None  # Set to "icon.ico" if you add a custom icon


def build():
    """Run PyInstaller to create the standalone executable."""
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--name", APP_NAME,
        "--windowed",           # No console window
        "--onedir",             # Directory bundle (faster startup than --onefile)
        "--noconfirm",          # Overwrite previous build
        "--clean",              # Clean build cache

        # Hidden imports that PyInstaller might miss
        "--hidden-import", "faster_whisper",
        "--hidden-import", "ctranslate2",
        "--hidden-import", "huggingface_hub",
        "--hidden-import", "sounddevice",
        "--hidden-import", "pynput",
        "--hidden-import", "pynput.keyboard",
        "--hidden-import", "pynput.keyboard._win32",
        "--hidden-import", "pynput.mouse",
        "--hidden-import", "pyperclip",
        "--hidden-import", "pyautogui",
        "--hidden-import", "numpy",

        # Collect all data files for faster-whisper / ctranslate2
        "--collect-data", "faster_whisper",
        "--collect-data", "ctranslate2",

        # Include sounddevice portaudio library
        "--collect-binaries", "sounddevice",
        "--collect-binaries", "ctranslate2",
    ]

    if ICON_PATH and os.path.exists(ICON_PATH):
        cmd.extend(["--icon", ICON_PATH])

    cmd.append(ENTRY_POINT)

    print(f"Building {APP_NAME}...")
    print(f"Command: {' '.join(cmd)}\n")

    result = subprocess.run(cmd, cwd=os.path.dirname(os.path.abspath(__file__)))

    if result.returncode == 0:
        dist_path = os.path.join("dist", APP_NAME)
        print(f"\n{'='*60}")
        print(f"  BUILD SUCCESSFUL!")
        print(f"  Output: {os.path.abspath(dist_path)}")
        print(f"  Run:    {os.path.join(dist_path, APP_NAME + '.exe')}")
        print(f"{'='*60}")
        print(f"\nTo distribute: zip the '{dist_path}' folder and share it.")
        print(f"Users just need to unzip and run {APP_NAME}.exe")
    else:
        print(f"\nBuild failed with exit code {result.returncode}")
        sys.exit(1)


if __name__ == "__main__":
    build()
