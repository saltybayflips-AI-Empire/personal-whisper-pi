"""
Auto-paste module for Personal Whisper.
Pastes transcribed text into the target window using clipboard + Ctrl+V.

The target window is whichever window was foreground when the user pressed
Ctrl+Space — captured by the caller and passed in as `target_hwnd`. Without
this, the user clicking away mid-transcription would cause the paste to
land in whatever window happened to be focused at paste time.

Uses pyperclip for clipboard and pyautogui for Ctrl+V simulation.
pyautogui uses a different OS mechanism than pynput, so the simulated
keystrokes don't interfere with our hotkey listener.
"""

import ctypes
import os
import sys
import threading
import time
import pyperclip

_IS_LINUX = sys.platform.startswith("linux")

try:
    import pyautogui
    # Disable pyautogui's built-in pause and failsafe for speed
    pyautogui.PAUSE = 0
    pyautogui.FAILSAFE = False
except Exception:
    # On Linux pyautogui needs an X display (fails on pure Wayland); the
    # Linux path below uses wtype/xdotool instead and never touches it.
    pyautogui = None

# Track our own PID so we don't paste back into Personal Whisper's own
# windows (history, settings, indicator) if the user happened to have one
# focused when they pressed Ctrl+Space.
_OWN_PID = os.getpid()

try:
    _user32 = ctypes.windll.user32
except (AttributeError, OSError):
    _user32 = None  # non-Windows; window-targeting becomes a no-op

# Serialize concurrent paste_text calls. The transcription callback runs in
# a per-recording daemon thread, so two rapid dictations can land in
# paste_text simultaneously — without a lock, one thread's clipboard-restore
# can clobber another thread's clipboard-set, which is exactly the
# "old text gets pasted" bug.
_paste_lock = threading.Lock()

# How long to wait for the OS clipboard to actually reflect our copy() before
# firing Ctrl+V. On Windows the clipboard API is technically synchronous, but
# in practice another process can briefly hold the clipboard and the change
# may not propagate instantly. 1 second is enough for every real-world case
# we've seen and short enough that a stuck clipboard doesn't hang the user.
_CLIPBOARD_PROPAGATION_DEADLINE_SEC = 1.0
_CLIPBOARD_POLL_INTERVAL_SEC = 0.02

# Time to wait after Ctrl+V before restoring the prior clipboard. Long enough
# that the focused app has finished consuming our paste; short enough that
# a fast follow-up dictation isn't held up.
_POST_PASTE_SETTLE_SEC = 0.15
_RESTORE_DELAY_SEC = 0.30
# Electron / Chromium apps (Claude, Slack, Chrome, VS Code, Discord, Teams...)
# consume a paste asynchronously and can read the clipboard well AFTER Ctrl+V
# returns. Restoring the prior clipboard too soon makes them paste the STALE
# value — the #1 user-reported bug. Give those apps a longer settle before we
# restore. Basenames are lowercase to match get_foreground_context().
_RESTORE_DELAY_ELECTRON_SEC = 0.80
_ELECTRON_APPS = {
    "claude.exe", "slack.exe", "chrome.exe", "msedge.exe", "brave.exe",
    "discord.exe", "teams.exe", "ms-teams.exe", "code.exe", "cursor.exe",
    "notion.exe", "obsidian.exe", "whatsapp.exe", "signal.exe", "spotify.exe",
    "figma.exe", "postman.exe", "1password.exe",
}


def _wait_for_clipboard(expected: str, deadline_sec: float) -> bool:
    """Poll the clipboard until it equals `expected`. Return True on success."""
    end = time.time() + deadline_sec
    while time.time() < end:
        try:
            if pyperclip.paste() == expected:
                return True
        except Exception:
            # Transient OpenClipboard failures (e.g. another app has it open)
            # are recoverable on retry.
            pass
        time.sleep(_CLIPBOARD_POLL_INTERVAL_SEC)
    return False


def get_focused_control_text(max_chars: int = 600) -> str:
    """Best-effort: return the text currently in the focused control of
    the foreground window. Used by AI cleanup to "tone-match" — if the
    user is replying inside an existing email thread, the LLM gets to
    see what the thread already says and matches register.

    Implementation: hop onto the foreground thread's input queue
    (AttachThreadInput) to call GetFocus() against the FOREIGN thread,
    then WM_GETTEXT on that handle. WM_GETTEXT works for native Win32
    Edit / RichEdit / Static controls (Outlook, Notepad, Word, native
    Slack windows, etc.) but does NOT return useful text for Electron /
    Chromium / WPF apps that draw their own UI. For those we silently
    return "" — the app+title context already gives the LLM something
    to work with.

    max_chars caps the returned string. We don't want a 50KB email body
    bloating every cleanup prompt; the LLM only needs enough context
    to feel the tone (a few hundred chars).
    """
    if _user32 is None:
        return ""
    try:
        kernel32 = ctypes.windll.kernel32
        fg = _user32.GetForegroundWindow()
        if not fg:
            return ""
        fg_thread = _user32.GetWindowThreadProcessId(fg, None)
        my_thread = kernel32.GetCurrentThreadId()
        # Attach so GetFocus() can resolve the foreground thread's caret.
        attached = bool(_user32.AttachThreadInput(my_thread, fg_thread, True))
        try:
            focused = _user32.GetFocus() if attached else 0
        finally:
            if attached:
                _user32.AttachThreadInput(my_thread, fg_thread, False)
        if not focused:
            return ""
        # WM_GETTEXTLENGTH / WM_GETTEXT
        WM_GETTEXTLENGTH = 0x000E
        WM_GETTEXT = 0x000D
        length = _user32.SendMessageW(focused, WM_GETTEXTLENGTH, 0, 0)
        if length <= 0:
            return ""
        # Cap at max_chars + a little headroom for the closing null
        if length > max_chars + 200:
            length = max_chars + 200
        buf = ctypes.create_unicode_buffer(length + 1)
        _user32.SendMessageW(focused, WM_GETTEXT, length + 1, buf)
        text = buf.value or ""
        # Trim aggressively — leading/trailing whitespace, normalize internal
        # whitespace to single spaces so the LLM sees a clean paragraph.
        text = " ".join(text.split())
        # Skip noise — single chars, super-short labels, etc.
        if len(text) < 25:
            return ""
        return text[:max_chars]
    except Exception:
        return ""


def get_foreground_context() -> tuple[int, str, str]:
    """Return (hwnd, app_basename, window_title) for the current foreground.

    app_basename: the .exe file name in lowercase ("slack.exe", "outlook.exe",
    "chrome.exe", "code.exe"). Useful as context for the AI cleanup prompt
    so the LLM can tone-match — Slack expects casual; Outlook expects more
    formal; a terminal expects code-like text with no punctuation hedging.

    window_title: the OS-level window title. Often contains useful hints
    too (the email subject, the channel name, the file being edited).

    All three components are best-effort; on failure we return (0, '', '').
    """
    if _user32 is None:
        return 0, '', ''
    try:
        hwnd = int(_user32.GetForegroundWindow())
    except Exception:
        return 0, '', ''
    if not hwnd:
        return 0, '', ''
    # Window title via GetWindowTextW
    title = ''
    try:
        length = _user32.GetWindowTextLengthW(hwnd)
        if length > 0:
            buf = ctypes.create_unicode_buffer(length + 1)
            _user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value or ''
    except Exception:
        pass
    # Process name via GetWindowThreadProcessId + QueryFullProcessImageNameW
    app = ''
    try:
        pid = ctypes.c_ulong(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value:
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            kernel32 = ctypes.windll.kernel32
            handle = kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value
            )
            if handle:
                try:
                    buf = ctypes.create_unicode_buffer(1024)
                    size = ctypes.c_ulong(1024)
                    if kernel32.QueryFullProcessImageNameW(
                        handle, 0, buf, ctypes.byref(size)
                    ):
                        # Take just the basename, lowercase for stable matching
                        app = os.path.basename(buf.value).lower()
                finally:
                    kernel32.CloseHandle(handle)
    except Exception:
        pass
    return hwnd, app, title


def get_foreground_hwnd() -> int:
    """Back-compat shim — returns just the HWND. Existing callers that
    only need the window handle (e.g. paste_text's target_hwnd) keep
    working without change."""
    hwnd, _, _ = get_foreground_context()
    return hwnd


def _is_safe_paste_target(hwnd: int) -> bool:
    """Return True iff `hwnd` is a foreign, live window we should paste to.

    Filters out:
      - Our own PID's windows (history, settings, floating indicator) —
        pasting into them is never what the user wants.
      - Closed / invalid window handles.
      - Untrusted zero handle.
    """
    if not hwnd or _user32 is None:
        return False
    try:
        if not _user32.IsWindow(hwnd):
            return False
        pid = ctypes.c_ulong(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value == _OWN_PID:
            return False
        return True
    except Exception:
        return False


def _focus_target_window(hwnd: int) -> bool:
    """Bring `hwnd` to the foreground before we Ctrl+V into it.

    Fast path — if the target is ALREADY the foreground window (common
    case: user stays on the target app while dictating), we do NOTHING
    and return True immediately. This avoids a nasty side effect of the
    Alt-tap trick used to bypass anti-focus-stealing: in apps like
    Outlook and Slack, an Alt keypress activates the menu bar, which
    swallows the subsequent Ctrl+V. KG hit this when paste worked in
    Claude (a chat input, no menu bar) but failed in email and Slack.

    Slow path — only when the target ISN'T already focused do we need
    to actually swap focus. Then we do the Alt-tap dance (Windows
    refuses arbitrary `SetForegroundWindow` calls from a background
    process unless the OS thinks user input is happening) and call
    SetForegroundWindow. If the target was minimized we un-minimize
    it so the paste doesn't disappear.

    Returns True on success, False on failure (caller falls back to
    current focus).
    """
    if _user32 is None or not hwnd:
        return False
    try:
        # Fast path: already focused → no Alt-tap, no SetForegroundWindow,
        # no side effects.
        if _user32.GetForegroundWindow() == hwnd:
            return True

        VK_MENU = 0x12          # Alt
        KEYEVENTF_KEYUP = 0x0002
        SW_RESTORE = 9
        # The Alt-tap trick — bypasses anti-focus-stealing. Only used
        # when we actually need to swap focus, because it has the side
        # effect of waking up the menu bar in Win32 / Electron apps.
        _user32.keybd_event(VK_MENU, 0, 0, 0)
        _user32.keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, 0)
        if _user32.IsIconic(hwnd):
            _user32.ShowWindow(hwnd, SW_RESTORE)
        ok = bool(_user32.SetForegroundWindow(hwnd))
        # Give Windows a moment to actually swap focus before we Ctrl+V.
        time.sleep(0.05)
        return ok
    except Exception:
        return False


def paste_text(text, target_hwnd: int = 0, clipboard_only: bool = False, app_name: str = ""):
    """
    Paste `text` into the target window using clipboard + Ctrl+V.

    target_hwnd: window handle captured by the caller at the moment the
    user pressed Ctrl+Space. If provided AND it's a foreign, live window,
    we restore focus to it right before sending Ctrl+V — that way the
    paste lands where the user expected it to, even if they clicked away
    during transcription. If target_hwnd is 0 (legacy callers), unknown,
    or points to our own process, we fall back to pasting into whatever
    currently has focus.

    clipboard_only: opt-in mode for remote-desktop workflows (e.g. RustDesk):
    copy the text to the clipboard and STOP — no focus restore, no Ctrl+V,
    no clipboard restore. The text stays on the clipboard so the user can
    switch to the remote session and Ctrl+V manually.
    """
    if not text or not text.strip():
        return

    with _paste_lock:
        # Save current clipboard so we can restore it after the paste. In
        # clipboard_only mode we INTENTIONALLY skip this — the dictated text
        # must live on the clipboard until the user pastes it themselves.
        old_clipboard = None
        if not clipboard_only:
            try:
                old_clipboard = pyperclip.paste()
            except Exception:
                old_clipboard = None

        try:
            # Copy our text to the clipboard
            pyperclip.copy(text)

            # Wait for the OS clipboard to actually reflect our copy. If the
            # clipboard hasn't caught up by deadline, copy once more before
            # giving up — that single extra retry catches the common case
            # where another process briefly held the clipboard.
            if not _wait_for_clipboard(text, _CLIPBOARD_PROPAGATION_DEADLINE_SEC):
                try:
                    pyperclip.copy(text)
                except Exception:
                    pass
                _wait_for_clipboard(text, 0.3)

            # Clipboard-only mode: we're done. The text is on the clipboard;
            # the user will paste it manually in their remote-desktop session.
            # The `finally` block's restore step is bypassed because we left
            # old_clipboard set to None above.
            if clipboard_only:
                return

            # Restore focus to the window the user was on when they pressed
            # the hotkey. Without this, an async transcription that took a
            # second or two would paste into whatever window happens to be
            # focused now — which is rarely the right window.
            if _is_safe_paste_target(target_hwnd):
                _focus_target_window(target_hwnd)

            # Send Ctrl+V via pyautogui (doesn't trigger pynput listener)
            pyautogui.hotkey("ctrl", "v")
            time.sleep(_POST_PASTE_SETTLE_SEC)

        except Exception as e:
            print("[Paste] ERROR: " + str(e), flush=True)

        finally:
            # Restore the user's original clipboard AFTER the target app has
            # consumed our paste. Two safeguards against the stale-paste bug:
            #   1. Adaptive delay — Electron/Chromium apps read the clipboard
            #      late, so wait longer for them before restoring.
            #   2. Verify-before-restore — only put the old clipboard back if
            #      OUR text is still on it. If something else changed it (the
            #      user copied something new, the app rewrote it), leave the
            #      newer content alone.
            if old_clipboard is not None:
                restore_delay = (
                    _RESTORE_DELAY_ELECTRON_SEC
                    if (app_name or "").lower() in _ELECTRON_APPS
                    else _RESTORE_DELAY_SEC
                )
                try:
                    time.sleep(restore_delay)
                    if pyperclip.paste() == text:
                        pyperclip.copy(old_clipboard)
                except Exception:
                    pass


# ══════════════════════════════════════════════════════════════════════
# Linux (Raspberry Pi OS / Debian / Ubuntu) — replaces the Win32 versions
# above. Uses wtype / xdotool / wl-clipboard / xclip via linux_desktop.
#
# config "linux_paste_mode":
#   "type"  (default) types the text as keystrokes — works everywhere,
#           including terminals, and never touches the clipboard.
#   "paste" clipboard + Ctrl+V (Ctrl+Shift+V in terminals) — faster for
#           very long dictations; restores the old clipboard afterwards.
# ══════════════════════════════════════════════════════════════════════
if _IS_LINUX:
    from personal_whisper import linux_desktop as _ld

    _LINUX_TERMINALS = {
        "lxterminal", "gnome-terminal-", "gnome-terminal-server", "xterm",
        "kitty", "alacritty", "foot", "konsole", "xfce4-terminal",
        "terminator", "tilix", "wezterm-gui", "qterminal", "urxvt",
    }

    def _linux_paste_mode() -> str:
        try:
            from personal_whisper.config import load_config
            return str(load_config().get("linux_paste_mode", "type")).lower()
        except Exception:
            return "type"

    def get_focused_control_text(max_chars: int = 600) -> str:  # noqa: F811
        return ""  # no portable way to read another app's text box on Linux

    def get_foreground_context() -> tuple[int, str, str]:  # noqa: F811
        return _ld.get_foreground_context()

    def get_foreground_hwnd() -> int:  # noqa: F811
        return _ld.get_foreground_context()[0]

    def paste_text(text, target_hwnd: int = 0, clipboard_only: bool = False,  # noqa: F811
                   app_name: str = ""):
        if not text or not text.strip():
            return
        with _paste_lock:
            if clipboard_only:
                _ld.copy_to_clipboard(text)
                return
            # X11 only: put focus back on the window the user started in.
            if target_hwnd:
                cur = _ld.get_foreground_context()[0]
                if cur and cur != target_hwnd:
                    _ld.focus_window(target_hwnd)
            if _linux_paste_mode() != "paste":
                if _ld.type_text(text):
                    return
                print("[Paste] typing failed — trying clipboard paste", flush=True)
            old = _ld.read_clipboard()
            if not _ld.copy_to_clipboard(text):
                return
            time.sleep(0.05)
            is_term = (app_name or "").lower() in _LINUX_TERMINALS
            _ld.send_paste_keys(terminal=is_term)
            time.sleep(_RESTORE_DELAY_ELECTRON_SEC)
            try:
                if old and _ld.read_clipboard() == text:
                    _ld.copy_to_clipboard(old)
            except Exception:
                pass


# ══════════════════════════════════════════════════════════════════════
# macOS — replaces the Win32 versions above. Clipboard (pbcopy) + Cmd+V,
# then the old clipboard is put back. Needs Accessibility permission for
# Cmd+V; without it the text is still left on the clipboard (Cmd+V by hand).
# ══════════════════════════════════════════════════════════════════════
if sys.platform == "darwin":
    from personal_whisper import mac_desktop as _md

    def get_focused_control_text(max_chars: int = 600) -> str:  # noqa: F811
        return ""  # reading another app's text box needs extra permissions

    def get_foreground_context() -> tuple:  # noqa: F811
        return _md.get_foreground_context()

    def get_foreground_hwnd() -> int:  # noqa: F811
        return _md.get_foreground_context()[0]

    def paste_text(text, target_hwnd: int = 0, clipboard_only: bool = False,  # noqa: F811
                   app_name: str = ""):
        if not text or not text.strip():
            return
        with _paste_lock:
            old = _md.read_clipboard()
            if not _md.copy_to_clipboard(text):
                print("[Paste] pbcopy failed", flush=True)
                return
            if clipboard_only:
                return
            # Put the user back in the app they started dictating in.
            if target_hwnd and target_hwnd != _OWN_PID:
                cur = _md.get_foreground_context()[0]
                if cur and cur != target_hwnd:
                    _md.focus_app(target_hwnd)
            elif target_hwnd == _OWN_PID:
                print("[Paste] own window focused — left on clipboard", flush=True)
                return
            time.sleep(0.05)
            if not _md.send_paste_keys():
                print("[Paste] Cmd+V failed — text is on the clipboard; "
                      "grant Accessibility to Personal Whisper", flush=True)
                return
            # Electron apps read the clipboard late; wait before restoring.
            time.sleep(_RESTORE_DELAY_ELECTRON_SEC)
            try:
                if old and _md.read_clipboard() == text:
                    _md.copy_to_clipboard(old)
            except Exception:
                pass
