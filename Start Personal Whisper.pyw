"""
Personal Whisper - Silent Launcher (no console window).
Double-click this file to start Personal Whisper.
"""
import sys
import os

# Disable bytecode caching
sys.dont_write_bytecode = True

# Figure out where this script lives
script_dir = os.path.dirname(os.path.abspath(__file__))

# Clear stale .pyc cache
cache_dir = os.path.join(script_dir, "personal_whisper", "__pycache__")
if os.path.isdir(cache_dir):
    import shutil
    try:
        shutil.rmtree(cache_dir)
    except Exception:
        pass

# Activate venv packages if available
venv_site = os.path.join(script_dir, "venv", "Lib", "site-packages")
if os.path.isdir(venv_site):
    sys.path.insert(0, venv_site)
sys.path.insert(0, script_dir)

# Bail out early on macOS / Linux with a helpful message. Must run
# BEFORE any Windows-only import (logger -> app -> auto_paste -> windll).
from personal_whisper.platform_guard import check_platform
check_platform()

# Set up file logging since we have no console
from personal_whisper.logger import setup_logging
setup_logging()

# Launch the app
try:
    from personal_whisper.app import main
    main()
except Exception as e:
    import traceback
    print("FATAL ERROR: " + str(e))
    traceback.print_exc()
