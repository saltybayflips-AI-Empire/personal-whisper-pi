"""
Launch Personal Whisper.
Run this script directly: python run.py
"""
import sys
import os

# IMPORTANT: Disable bytecode caching so source changes always take effect
sys.dont_write_bytecode = True

# Clear any stale .pyc files on startup
_pkg_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "personal_whisper", "__pycache__")
if os.path.isdir(_pkg_dir):
    import shutil
    try:
        shutil.rmtree(_pkg_dir)
        print("Cleared bytecode cache.")
    except Exception:
        pass

import traceback

# Bail out early on macOS / Linux with a helpful message before any
# Windows-only import runs. Stdlib only.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from personal_whisper.platform_guard import check_platform
check_platform()


def main():
    print("=" * 50)
    print("  Personal Whisper - Starting up...")
    print("=" * 50)
    print()

    # Step 1: Check dependencies
    print("[1/5] Checking dependencies...")
    missing = []
    for module_name, package_name in [
        ("PyQt6", "PyQt6"),
        ("faster_whisper", "faster-whisper"),
        ("sounddevice", "sounddevice"),
        ("numpy", "numpy"),
        # Linux reads the hotkey with evdev (pynput needs an X display)
        (("evdev", "evdev") if sys.platform.startswith("linux") else ("pynput", "pynput")),
        ("pyperclip", "pyperclip"),
    ]:
        try:
            __import__(module_name)
            print(f"       {module_name} ... OK")
        except ImportError:
            print(f"       {module_name} ... MISSING")
            missing.append(package_name)

    if missing:
        print()
        print("ERROR: Missing dependencies. Install them with:")
        print(f"  pip install {' '.join(missing)}")
        print()
        print("Or run:  pip install -r requirements.txt")
        input("Press Enter to exit...")
        sys.exit(1)

    print()
    print("[2/5] Loading application modules...")
    try:
        from personal_whisper.app import PersonalWhisperApp
        print("       All modules loaded OK")
    except Exception as e:
        print(f"ERROR loading modules: {e}")
        traceback.print_exc()
        input("Press Enter to exit...")
        sys.exit(1)

    print()
    print("[3/5] Creating application...")
    try:
        app = PersonalWhisperApp()
    except Exception as e:
        print(f"ERROR creating application: {e}")
        traceback.print_exc()
        input("Press Enter to exit...")
        sys.exit(1)

    print()
    print("[4/5] Application created successfully!")
    print()
    print("[5/5] Launching GUI...")
    print()
    print("-" * 50)
    print("  Personal Whisper is running!")
    print("  - Hold Ctrl+Space to dictate")
    print("  - Check your system tray for the icon")
    print("  - Right-click tray icon for options")
    print("  - Close this window to quit")
    print("-" * 50)
    print()

    try:
        app.run()
    except Exception as e:
        print(f"ERROR during runtime: {e}")
        traceback.print_exc()
        input("Press Enter to exit...")
        sys.exit(1)


if __name__ == "__main__":
    main()
