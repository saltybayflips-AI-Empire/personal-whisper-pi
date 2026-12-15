"""
Manage Windows startup shortcut for Personal Whisper.

The "Start with Windows" checkbox in Settings calls add_to_startup() /
remove_from_startup() from here. is_in_startup() drives the checkbox's
initial state.
"""
import os
import subprocess
import sys

_LINUX = sys.platform.startswith("linux")
_MAC = sys.platform == "darwin"


def _linux_launcher():
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                        "personal-whisper.sh")


def _get_paths():
    """Return (bat_path, project_dir, startup_folder, shortcut_path).

    HISTORICAL NOTE: the layout went FLAT in May 2026. The OLD structure
    was `Personal Whisper Flow/app/personal_whisper/`, and the original
    walk did two dirnames to climb back to the project root. The CURRENT
    structure is just `Personal Whisper/personal_whisper/` — ONE dirname
    from this module reaches the project root that holds the launcher
    .bat. The old two-dirname walk silently resolved to
    `~/OneDrive/Desktop`, where there's no `Start Personal Whisper.bat`,
    so `os.path.exists(bat_path)` returned False and add_to_startup()
    silently bailed. Result: the Settings "Start with Windows" checkbox
    appeared to do nothing.
    """
    pkg_dir = os.path.dirname(__file__)               # personal_whisper/
    project_dir = os.path.dirname(pkg_dir)            # Personal Whisper/
    bat_path = os.path.join(project_dir, "Start Personal Whisper.bat")

    startup_folder = os.path.join(
        os.environ.get("APPDATA", ""),
        "Microsoft", "Windows", "Start Menu", "Programs", "Startup"
    )
    shortcut_path = os.path.join(startup_folder, "Personal Whisper.lnk")
    return bat_path, project_dir, startup_folder, shortcut_path


def is_in_startup():
    """Check if the startup shortcut exists."""
    if _MAC:
        from personal_whisper.mac_desktop import autostart_enabled
        return autostart_enabled()
    if _LINUX:
        from personal_whisper.linux_desktop import autostart_enabled
        return autostart_enabled()
    _, _, _, shortcut_path = _get_paths()
    return os.path.exists(shortcut_path)


def add_to_startup():
    """Create a startup shortcut. Returns True on success."""
    if _MAC:
        from personal_whisper.mac_desktop import enable_autostart
        return enable_autostart()
    if _LINUX:
        from personal_whisper.linux_desktop import enable_autostart
        return enable_autostart(_linux_launcher())
    bat_path, project_dir, startup_folder, shortcut_path = _get_paths()

    if not os.path.exists(bat_path):
        print(f"[startup] launcher not found: {bat_path}")
        return False
    if not os.path.isdir(startup_folder):
        print(f"[startup] Startup folder not found: {startup_folder}")
        return False

    ps_command = f'''
$ws = New-Object -ComObject WScript.Shell
$shortcut = $ws.CreateShortcut("{shortcut_path}")
$shortcut.TargetPath = "{bat_path}"
$shortcut.WorkingDirectory = "{project_dir}"
$shortcut.WindowStyle = 7
$shortcut.Description = "Personal Whisper - Voice Dictation"
$shortcut.Save()
'''
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_command],
            capture_output=True, text=True
        )
        if result.returncode != 0:
            print(f"[startup] PowerShell error: {result.stderr[:200]}")
            return False
        return True
    except Exception as e:
        print(f"[startup] exception: {e}")
        return False


def remove_from_startup():
    """Remove the startup shortcut."""
    if _MAC:
        from personal_whisper.mac_desktop import disable_autostart
        return disable_autostart()
    if _LINUX:
        from personal_whisper.linux_desktop import disable_autostart
        return disable_autostart()
    _, _, _, shortcut_path = _get_paths()
    try:
        if os.path.exists(shortcut_path):
            os.remove(shortcut_path)
        return True
    except Exception:
        return False
