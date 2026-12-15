"""
Adds Personal Whisper to Windows startup so it launches automatically on boot.
Run this once: python add_to_startup.py
"""
import os
import sys

def add_to_startup():
    # Paths — project root IS this script's directory under the flat
    # layout. Old code walked one extra `dirname` for a nested
    # `Personal Whisper Flow/app/` structure that no longer exists,
    # which made this script silently fail (the bat_path it constructed
    # didn't exist).
    project_dir = os.path.dirname(os.path.abspath(__file__))
    bat_path = os.path.join(project_dir, "Start Personal Whisper.bat")

    # Windows Startup folder
    startup_folder = os.path.join(
        os.environ.get("APPDATA", ""),
        "Microsoft", "Windows", "Start Menu", "Programs", "Startup"
    )

    shortcut_path = os.path.join(startup_folder, "Personal Whisper.lnk")

    if not os.path.exists(bat_path):
        print(f"ERROR: Cannot find {bat_path}")
        return False

    if not os.path.isdir(startup_folder):
        print(f"ERROR: Startup folder not found at {startup_folder}")
        return False

    # Create shortcut using Windows Script Host
    try:
        import subprocess
        # Use PowerShell to create a .lnk shortcut
        ps_command = f'''
$ws = New-Object -ComObject WScript.Shell
$shortcut = $ws.CreateShortcut("{shortcut_path}")
$shortcut.TargetPath = "{bat_path}"
$shortcut.WorkingDirectory = "{project_dir}"
$shortcut.WindowStyle = 7
$shortcut.Description = "Personal Whisper - Voice Dictation"
$shortcut.Save()
'''
        result = subprocess.run(
            ["powershell", "-Command", ps_command],
            capture_output=True, text=True
        )
        if result.returncode == 0:
            print("Personal Whisper has been added to Windows startup!")
            print(f"Shortcut created at: {shortcut_path}")
            print("It will now launch automatically when you log in.")
            return True
        else:
            print(f"ERROR: {result.stderr}")
            return False
    except Exception as e:
        print(f"ERROR: {e}")
        return False


if __name__ == "__main__":
    add_to_startup()
    input("\nPress Enter to close...")
