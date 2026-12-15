"""
Personal Whisper - Setup & Launcher
Double-click this file or run: python launch.py

Handles virtual environment creation, dependency installation,
and launching the app automatically.
"""
import subprocess
import sys
import os

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
VENV_DIR = os.path.join(SCRIPT_DIR, "venv")
VENV_PYTHON = os.path.join(VENV_DIR, "Scripts", "python.exe")
REQUIREMENTS = os.path.join(SCRIPT_DIR, "requirements.txt")
RUN_SCRIPT = os.path.join(SCRIPT_DIR, "run.py")

# Bail out early on macOS / Linux with a helpful message before we
# bother creating a venv or installing anything.
sys.path.insert(0, SCRIPT_DIR)
from personal_whisper.platform_guard import check_platform
check_platform()


def main():
    print("=" * 50)
    print("  Personal Whisper - Launcher")
    print("=" * 50)
    print()
    print(f"  Python:  {sys.version.split()[0]}")
    print(f"  Folder:  {SCRIPT_DIR}")
    print()

    # Step 1: Create venv if it doesn't exist
    if not os.path.exists(VENV_PYTHON):
        print("[1/2] First-time setup: creating virtual environment...")
        print("      This only happens once.")
        print()
        result = subprocess.run(
            [sys.executable, "-m", "venv", VENV_DIR],
            cwd=SCRIPT_DIR,
        )
        if result.returncode != 0:
            print()
            print("ERROR: Could not create virtual environment.")
            input("Press Enter to exit...")
            return

        print("      Installing dependencies (may take 1-2 minutes)...")
        print()
        result = subprocess.run(
            [VENV_PYTHON, "-m", "pip", "install", "-r", REQUIREMENTS],
            cwd=SCRIPT_DIR,
        )
        if result.returncode != 0:
            print()
            print("ERROR: Could not install dependencies.")
            input("Press Enter to exit...")
            return

        print()
        print("[2/2] Setup complete!")
        print()
    else:
        print("Virtual environment found.")
        print()

    # Step 2: Launch the app using the venv Python
    print("Launching Personal Whisper...")
    print("-" * 50)
    print()
    result = subprocess.run(
        [VENV_PYTHON, RUN_SCRIPT],
        cwd=SCRIPT_DIR,
    )

    if result.returncode != 0:
        print()
        print(f"App exited with error code {result.returncode}")

    print()
    input("Press Enter to close this window...")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print()
        print(f"UNEXPECTED ERROR: {e}")
        import traceback
        traceback.print_exc()
        print()
        input("Press Enter to close this window...")
