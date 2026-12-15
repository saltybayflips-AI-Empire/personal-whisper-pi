"""
macOS helpers for Personal Whisper (Intel and Apple Silicon Macs).

Everything Windows does through Win32 is done here with what every Mac
already has:

  clipboard   : pbcopy / pbpaste
  paste keys  : Cmd+V posted with pynput (Quartz events) -> osascript fallback
  focused app : NSWorkspace (pyobjc, installed with pynput) -> osascript
  beep        : short sine chirp through sounddevice
  autostart   : ~/Library/LaunchAgents/com.saltybayflips.personalwhisper.plist

macOS permissions (one time, System Settings > Privacy & Security):
  Microphone       - to hear you
  Input Monitoring - to see the Ctrl+Space hold from any app
  Accessibility    - to press Cmd+V into the app you are in
They are granted to "Personal Whisper" (the app bundle install_mac.sh makes).
doctor() reports which are missing.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

APP_NAME = "Personal Whisper"
LAUNCH_AGENT_LABEL = "com.saltybayflips.personalwhisper"


def _run(cmd, input_text=None, timeout=3.0):
    try:
        return subprocess.run(cmd, input=input_text, capture_output=True,
                              text=True, timeout=timeout)
    except Exception as e:  # tool missing / timeout
        print(f"[mac] {cmd[0]} failed: {e}", flush=True)
        return None


# ── Clipboard ─────────────────────────────────────────────────────────

def copy_to_clipboard(text: str) -> bool:
    r = _run(["pbcopy"], input_text=text)
    return bool(r and r.returncode == 0)


def read_clipboard() -> str:
    r = _run(["pbpaste"])
    return r.stdout if (r and r.returncode == 0) else ""


# ── Keys ──────────────────────────────────────────────────────────────

def send_paste_keys() -> bool:
    """Press Cmd+V in the frontmost app. Needs Accessibility permission."""
    try:
        from pynput.keyboard import Controller, Key
        kb = Controller()
        with kb.pressed(Key.cmd):
            kb.press("v")
            kb.release("v")
        return True
    except Exception as e:
        print(f"[mac] pynput Cmd+V failed ({e}); trying osascript", flush=True)
    r = _run(["osascript", "-e",
              'tell application "System Events" to keystroke "v" using command down'])
    return bool(r and r.returncode == 0)


# ── Focused app ───────────────────────────────────────────────────────

def get_foreground_context() -> tuple:
    """(pid, app_name, window_title). Title is "" (needs Screen Recording)."""
    try:
        from AppKit import NSWorkspace
        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is not None:
            return int(app.processIdentifier()), str(app.localizedName() or ""), ""
    except Exception:
        pass
    r = _run(["osascript", "-e",
              'tell application "System Events" to get {unix id, name} of '
              'first application process whose frontmost is true'])
    if r and r.returncode == 0 and "," in r.stdout:
        pid, name = r.stdout.strip().split(",", 1)
        try:
            return int(pid.strip()), name.strip(), ""
        except ValueError:
            pass
    return 0, "", ""


def focus_app(pid: int) -> bool:
    """Bring the app the user started dictating in back to the front."""
    if not pid:
        return False
    try:
        from AppKit import NSRunningApplication
        app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
        if app is not None:
            app.activateWithOptions_(1 << 1)  # NSApplicationActivateIgnoringOtherApps
            time.sleep(0.08)
            return True
    except Exception:
        pass
    return False


# ── Beep ──────────────────────────────────────────────────────────────

def beep(freq: int, duration_ms: int) -> None:
    from personal_whisper.linux_desktop import beep as _sine_beep  # pure sounddevice
    _sine_beep(freq, duration_ms)


# ── Autostart (login) ─────────────────────────────────────────────────

def _agent_path() -> str:
    return os.path.expanduser(f"~/Library/LaunchAgents/{LAUNCH_AGENT_LABEL}.plist")


def app_bundle_path() -> str:
    return os.path.expanduser(f"~/Applications/{APP_NAME}.app")


def autostart_enabled() -> bool:
    return os.path.exists(_agent_path())


def enable_autostart(_launcher: str = "") -> bool:
    """Start at login. Launch through `open` so macOS treats it as the
    Personal Whisper app (permissions are granted to the app, not Python)."""
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{LAUNCH_AGENT_LABEL}</string>
  <key>ProgramArguments</key><array>
    <string>/usr/bin/open</string><string>-a</string><string>{app_bundle_path()}</string>
  </array>
  <key>RunAtLoad</key><true/>
</dict></plist>
"""
    try:
        os.makedirs(os.path.dirname(_agent_path()), exist_ok=True)
        with open(_agent_path(), "w", encoding="utf-8") as f:
            f.write(plist)
        return True
    except Exception as e:
        print(f"[mac] autostart failed: {e}", flush=True)
        return False


def disable_autostart() -> bool:
    try:
        if os.path.exists(_agent_path()):
            os.remove(_agent_path())
        return True
    except Exception:
        return False


# ── Permissions ───────────────────────────────────────────────────────

def accessibility_ok(prompt: bool = False) -> bool:
    try:
        from ApplicationServices import AXIsProcessTrustedWithOptions
        opts = {"AXTrustedCheckOptionPrompt": bool(prompt)}
        return bool(AXIsProcessTrustedWithOptions(opts))
    except Exception:
        try:
            from ApplicationServices import AXIsProcessTrusted
            return bool(AXIsProcessTrusted())
        except Exception:
            return False


def input_monitoring_ok(prompt: bool = False) -> bool:
    """IOHIDCheckAccess(kIOHIDRequestTypeListenEvent) == granted."""
    try:
        import ctypes
        iokit = ctypes.cdll.LoadLibrary(
            "/System/Library/Frameworks/IOKit.framework/IOKit")
        if prompt:
            iokit.IOHIDRequestAccess.restype = ctypes.c_bool
            iokit.IOHIDRequestAccess(1)
        iokit.IOHIDCheckAccess.restype = ctypes.c_uint32
        return iokit.IOHIDCheckAccess(1) == 0  # 0 = granted
    except Exception:
        return False


def request_permissions() -> None:
    """Show the macOS permission prompts (first launch)."""
    if not input_monitoring_ok():
        input_monitoring_ok(prompt=True)
    if not accessibility_ok():
        accessibility_ok(prompt=True)


def doctor() -> list:
    out = [f"macOS {_run(['sw_vers', '-productVersion']).stdout.strip() if _run(['sw_vers', '-productVersion']) else '?'}"
           f" · {os.uname().machine} · Python {sys.version.split()[0]}"]
    for name, ok in (("pbcopy", _run(["which", "pbcopy"])),
                     ("osascript", _run(["which", "osascript"]))):
        out.append(f"{'OK ' if ok and ok.returncode == 0 else 'MISSING'} {name}")
    try:
        import pynput  # noqa: F401
        out.append("OK  pynput (hotkey + Cmd+V)")
    except Exception as e:
        out.append(f"MISSING pynput: {e}")
    try:
        import sounddevice as sd
        dev = sd.query_devices(kind="input")
        out.append(f"OK  microphone: {dev.get('name', '?')}")
    except Exception as e:
        out.append(f"MISSING microphone: {e}")
    out.append(("OK " if input_monitoring_ok() else "TODO") +
               " Input Monitoring (System Settings > Privacy & Security)")
    out.append(("OK " if accessibility_ok() else "TODO") +
               " Accessibility (System Settings > Privacy & Security)")
    return out
