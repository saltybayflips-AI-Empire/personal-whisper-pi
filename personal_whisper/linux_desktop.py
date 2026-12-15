"""
Linux desktop helpers for Personal Whisper (Raspberry Pi OS / Debian / Ubuntu).

Everything Windows did through Win32 (clipboard, Ctrl+V, "which window is
focused", beeps) is done here with small command-line tools, so it works on
BOTH display systems a Pi can run:

  Wayland (Pi OS Bookworm default: labwc / wayfire)
      type / keys : wtype            (apt install wtype)
                    ydotool          (fallback; needs ydotoold running)
      clipboard   : wl-copy/wl-paste (apt install wl-clipboard)
      focused app : not available on Wayland by design -> returns ""

  X11 (Pi OS "X11" option in raspi-config, most older distros)
      type / keys : xdotool          (apt install xdotool)
      clipboard   : xclip or xsel    (apt install xclip)
      focused app : xdotool getactivewindow + /proc/<pid>/comm

Each tool is optional — we try them in order and log which one worked, so
"nothing pasted" always leaves a line in ~/.personal_whisper/app.log that
names the missing tool.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time

_OWN_PID = os.getpid()
_TIMEOUT = 10


def session_type() -> str:
    """'wayland', 'x11' or 'unknown'."""
    st = (os.environ.get("XDG_SESSION_TYPE") or "").lower()
    if st in ("wayland", "x11"):
        return st
    if os.environ.get("WAYLAND_DISPLAY"):
        return "wayland"
    if os.environ.get("DISPLAY"):
        return "x11"
    return "unknown"


def _have(tool: str) -> bool:
    return shutil.which(tool) is not None


def _run(args: list[str], input_text: str | None = None) -> bool:
    try:
        r = subprocess.run(
            args,
            input=(input_text.encode("utf-8") if input_text is not None else None),
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
            timeout=_TIMEOUT,
        )
        if r.returncode != 0:
            err = (r.stderr or b"").decode("utf-8", "replace").strip()
            print(f"[Linux] {args[0]} failed ({r.returncode}): {err[:200]}", flush=True)
            return False
        return True
    except Exception as e:
        print(f"[Linux] {args[0]} error: {e}", flush=True)
        return False


def _out(args: list[str]) -> str:
    try:
        r = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           timeout=_TIMEOUT)
        if r.returncode == 0:
            return r.stdout.decode("utf-8", "replace")
    except Exception:
        pass
    return ""


# ── Clipboard ─────────────────────────────────────────────────────────

def copy_to_clipboard(text: str) -> bool:
    wl = session_type() == "wayland"
    if wl and _have("wl-copy"):
        # wl-copy forks a tiny server that keeps the selection alive.
        try:
            subprocess.Popen(["wl-copy"], stdin=subprocess.PIPE,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
                             ).communicate(text.encode("utf-8"), timeout=_TIMEOUT)
            return True
        except Exception as e:
            print(f"[Linux] wl-copy error: {e}", flush=True)
    if _have("xclip") and _run(["xclip", "-selection", "clipboard"], text):
        return True
    if _have("xsel") and _run(["xsel", "--clipboard", "--input"], text):
        return True
    try:
        import pyperclip
        pyperclip.copy(text)
        return True
    except Exception as e:
        print(f"[Linux] no clipboard tool worked ({e}). "
              f"Install: sudo apt install wl-clipboard xclip", flush=True)
        return False


def read_clipboard() -> str:
    if session_type() == "wayland" and _have("wl-paste"):
        return _out(["wl-paste", "--no-newline"])
    if _have("xclip"):
        return _out(["xclip", "-selection", "clipboard", "-o"])
    if _have("xsel"):
        return _out(["xsel", "--clipboard", "--output"])
    try:
        import pyperclip
        return pyperclip.paste() or ""
    except Exception:
        return ""


# ── Keystrokes ────────────────────────────────────────────────────────

def type_text(text: str) -> bool:
    """Type `text` into the focused window as real keystrokes.

    Works in terminals too (no Ctrl+V vs Ctrl+Shift+V problem), which is
    why it's the default on Linux.
    """
    wl = session_type() == "wayland"
    if wl and _have("wtype"):
        if _run(["wtype", "-"], text):
            return True
    if wl and _have("ydotool"):
        # positional text works on both old (0.1.x, Debian) and new ydotool
        if _run(["ydotool", "type", "--", text]):
            return True
    if _have("xdotool") and os.environ.get("DISPLAY"):
        # --delay 2 ms/char keeps long dictations quick; --clearmodifiers
        # stops a still-held Ctrl from turning letters into shortcuts.
        if _run(["xdotool", "type", "--clearmodifiers", "--delay", "2",
                 "--file", "-"], text):
            return True
    print("[Linux] Could not type text — install wtype (Wayland) or "
          "xdotool (X11): sudo apt install wtype xdotool", flush=True)
    return False


def send_paste_keys(terminal: bool = False) -> bool:
    """Press Ctrl+V (or Ctrl+Shift+V for terminals)."""
    wl = session_type() == "wayland"
    if wl and _have("wtype"):
        args = ["wtype", "-M", "ctrl"]
        if terminal:
            args += ["-M", "shift"]
        args += ["-k", "v"]
        if terminal:
            args += ["-m", "shift"]
        args += ["-m", "ctrl"]
        if _run(args):
            return True
    if wl and _have("ydotool"):
        # Linux input keycodes: 29=LeftCtrl 42=LeftShift 47=V
        seq = ["29:1"] + (["42:1"] if terminal else []) + ["47:1", "47:0"] \
            + (["42:0"] if terminal else []) + ["29:0"]
        if _run(["ydotool", "key"] + seq):
            return True
    if _have("xdotool") and os.environ.get("DISPLAY"):
        if _run(["xdotool", "key", "--clearmodifiers",
                 "ctrl+shift+v" if terminal else "ctrl+v"]):
            return True
    print("[Linux] Could not press Ctrl+V — install wtype (Wayland) or "
          "xdotool (X11)", flush=True)
    return False


# ── Focused window ────────────────────────────────────────────────────

def get_foreground_context() -> tuple[int, str, str]:
    """(window_id, app_name, title). X11 only; Wayland returns (0,'','')."""
    if session_type() != "x11" or not _have("xdotool"):
        return 0, "", ""
    wid = _out(["xdotool", "getactivewindow"]).strip()
    if not wid.isdigit():
        return 0, "", ""
    title = _out(["xdotool", "getwindowname", wid]).strip()
    app = ""
    pid = _out(["xdotool", "getwindowpid", wid]).strip()
    if pid.isdigit():
        if int(pid) == _OWN_PID:
            app = "personal-whisper"
        else:
            try:
                with open(f"/proc/{pid}/comm", "r") as f:
                    app = f.read().strip().lower()
            except OSError:
                pass
    return int(wid), app, title


def focus_window(wid: int) -> None:
    if wid and session_type() == "x11" and _have("xdotool"):
        _run(["xdotool", "windowactivate", "--sync", str(wid)])


# ── Sound ─────────────────────────────────────────────────────────────

def beep(freq: int, duration_ms: int) -> None:
    """Short sine-wave chirp (replacement for Windows winsound.Beep)."""
    def _play():
        try:
            import numpy as np
            import sounddevice as sd
            sr = 44100
            n = int(sr * duration_ms / 1000)
            t = np.arange(n) / sr
            tone = 0.25 * np.sin(2 * np.pi * freq * t)
            fade = min(n // 4, int(sr * 0.01))
            if fade:
                ramp = np.linspace(0, 1, fade)
                tone[:fade] *= ramp
                tone[-fade:] *= ramp[::-1]
            sd.play(tone.astype("float32"), sr)
            sd.wait()
        except Exception:
            pass  # no speaker / no output device — silence is fine
    threading.Thread(target=_play, daemon=True).start()


# ── Autostart (desktop login) ─────────────────────────────────────────

def _autostart_path() -> str:
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "autostart", "personal-whisper.desktop")


def autostart_enabled() -> bool:
    return os.path.exists(_autostart_path())


def enable_autostart(launcher: str) -> bool:
    path = _autostart_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write("[Desktop Entry]\nType=Application\nName=Personal Whisper\n"
                f"Exec=\"{launcher}\"\nX-GNOME-Autostart-enabled=true\n"
                "Terminal=false\n")
    return True


def disable_autostart() -> bool:
    try:
        os.remove(_autostart_path())
    except FileNotFoundError:
        pass
    return True


def doctor() -> list[str]:
    """Human-readable checklist of what this machine has / is missing."""
    lines = [f"session: {session_type()}"]
    for tool in ("wtype", "ydotool", "wl-copy", "wl-paste", "xdotool", "xclip", "xsel"):
        lines.append(f"{tool:9s}: {'yes' if _have(tool) else 'missing'}")
    try:
        import evdev  # noqa: F401
        devs = [p for p in os.listdir("/dev/input") if p.startswith("event")]
        readable = [p for p in devs if os.access(f"/dev/input/{p}", os.R_OK)]
        lines.append(f"evdev    : yes, {len(readable)}/{len(devs)} input devices readable"
                     + ("" if readable else "  <- run: sudo usermod -aG input $USER, then log out/in"))
    except Exception as e:
        lines.append(f"evdev    : missing ({e})")
    return lines
