"""
Platform guard — bail out cleanly with a helpful message when someone
clones the repo on macOS or Linux and tries to run Personal Whisper.

The tool itself is Windows-only today (auto_paste.py and startup.py both
use Win32 APIs that don't exist on other OSes), and without this guard a
Mac user would hit a confusing ImportError on `ctypes.windll` somewhere
deep in the import chain. This module is dependency-free stdlib so it
works BEFORE any pip install runs.

Called at the very top of every Python entry point (Start Personal
Whisper.pyw, launch.py, run.py).
"""
from __future__ import annotations

import sys


_MAC_MESSAGE = """\
Personal Whisper doesn't run on macOS yet.

The good news: your Mac already has built-in dictation that works
similarly. Here's how to use it:

  1.  Open  System Settings  ->  Keyboard  ->  Dictation
  2.  Toggle Dictation  ON.  (First time, macOS downloads an offline
      language model -- takes a few minutes. After that it works fully
      offline on Apple Silicon Macs.)
  3.  Press the  Fn  key TWICE  to start dictating in any text field,
      anywhere -- email, Slack, browser, Notes, Word. Press Fn again
      to stop. You can change the shortcut in the same Dictation
      settings panel.
  4.  Say "period", "comma", "new line", "question mark" etc. for
      punctuation. Newer macOS versions also auto-punctuate if you
      just talk naturally.

Want custom shorthand (like "addr" -> your full address)?
  System Settings  ->  Keyboard  ->  Text Replacements

If you outgrow Apple Dictation and want something closer to Personal
Whisper (streaming + AI cleanup + custom dictionary), look at:

  -  Wispr Flow free tier   https://wisprflow.ai
  -  MacWhisper             https://goodsnooze.gumroad.com/l/macwhisper

A native Mac port of Personal Whisper itself is possible but not yet
built. If you really want this exact tool on your Mac, let Khalil know.
"""

_LINUX_MESSAGE = """\
Personal Whisper doesn't run on Linux yet.

The tool is Windows-only today -- the auto-paste, startup-registration,
and window-context code all use Win32 APIs that don't exist on Linux.
A Linux port is possible (xdotool / wlroots) but not yet built. If
you'd like it ported, let Khalil know.

In the meantime, options for voice dictation on Linux:

  -  nerd-dictation     https://github.com/ideasman42/nerd-dictation
                        (local Vosk model, hold-to-talk via xdotool)
  -  whisper.cpp        https://github.com/ggerganov/whisper.cpp
                        (run Whisper locally; CLI-driven)
"""


def _show_gui_dialog(title: str, body: str) -> bool:
    """Try to pop up a Tk message box so users who launched via .pyw
    (no console) still see the message. Returns True if shown."""
    try:
        import tkinter as _tk
        from tkinter import messagebox as _mb
        root = _tk.Tk()
        root.withdraw()
        _mb.showinfo(title, body)
        try:
            root.destroy()
        except Exception:
            pass
        return True
    except Exception:
        return False


def check_platform() -> None:
    """Exit cleanly with a helpful message on non-Windows platforms.
    No-op on Windows."""
    if (sys.platform.startswith("win") or sys.platform.startswith("linux")
            or sys.platform == "darwin"):
        return  # Linux (incl. Raspberry Pi) + macOS supported since Dec 2026

    if sys.platform == "darwin":
        title = "Personal Whisper - macOS not supported (yet)"
        body = _MAC_MESSAGE
    else:
        title = "Personal Whisper - Linux not supported (yet)"
        body = _LINUX_MESSAGE

    # Always print — works for terminal launches.
    print("=" * 64)
    print(title)
    print("=" * 64)
    print()
    print(body)

    # Also try a GUI dialog — covers double-click-launched .pyw / .command
    # users who don't have a visible terminal.
    _show_gui_dialog(title, body)

    sys.exit(0)
