"""Linux-port checks that run without a desktop, mic or keyboard.

    ./venv/bin/python -m pytest -q tests/test_linux.py      (or just run it)

Fakes wtype/xdotool/wl-copy as tiny scripts on PATH that record what they
were asked to do, and feeds the evdev hotkey listener synthetic key events.
"""
import os
import stat
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _fake_tools(names):
    d = tempfile.mkdtemp()
    log = os.path.join(d, "calls.log")
    for n in names:
        p = os.path.join(d, n)
        with open(p, "w") as f:
            f.write("#!/bin/sh\n"
                    f'echo "{n} $* | $(cat 2>/dev/null)" >> "{log}"\n')
        os.chmod(p, os.stat(p).st_mode | stat.S_IEXEC)
    os.environ["PATH"] = d + os.pathsep + "/usr/bin:/bin"
    return log


def _read(log):
    return open(log).read() if os.path.exists(log) else ""


def test_wayland_type_uses_wtype():
    log = _fake_tools(["wtype", "wl-copy", "wl-paste"])
    os.environ["XDG_SESSION_TYPE"] = "wayland"
    from personal_whisper import linux_desktop as ld
    assert ld.session_type() == "wayland"
    assert ld.type_text("Hello Brad.")
    assert "wtype - | Hello Brad." in _read(log)


def test_x11_type_uses_xdotool():
    log = _fake_tools(["xdotool", "xclip"])
    os.environ["XDG_SESSION_TYPE"] = "x11"
    os.environ["DISPLAY"] = ":0"
    from personal_whisper import linux_desktop as ld
    assert ld.type_text("Hi there")
    out = _read(log)
    assert "xdotool type --clearmodifiers --delay 2 --file -" in out and "Hi there" in out


def test_terminal_paste_keys():
    log = _fake_tools(["wtype"])
    os.environ["XDG_SESSION_TYPE"] = "wayland"
    from personal_whisper import linux_desktop as ld
    assert ld.send_paste_keys(terminal=True)
    assert "wtype -M ctrl -M shift -k v -m shift -m ctrl" in _read(log)


def test_paste_text_routes_to_linux():
    log = _fake_tools(["wtype", "wl-copy", "wl-paste"])
    os.environ["XDG_SESSION_TYPE"] = "wayland"
    from personal_whisper import auto_paste
    auto_paste.paste_text("Dictated words.", target_hwnd=0, app_name="")
    assert "wtype - | Dictated words." in _read(log)


def test_evdev_hotkey_state_machine():
    from evdev import ecodes
    from personal_whisper.linux_hotkeys import EvdevHotkeyListener
    hits = []
    hk = EvdevHotkeyListener(
        modifier="ctrl", key="space",
        on_press=lambda: hits.append("press"),
        on_release=lambda: hits.append("release"),
        on_paste_last=lambda: hits.append("paste_last"),
        paste_last_combo="ctrl+alt+v")
    C, S, E, A, V = (ecodes.KEY_LEFTCTRL, ecodes.KEY_SPACE, ecodes.KEY_ESC,
                     ecodes.KEY_LEFTALT, ecodes.KEY_V)
    hk._handle(C, 1); hk._handle(S, 1); hk._handle(S, 2); hk._handle(S, 2)
    hk._handle(E, 1); hk._handle(E, 0)          # Esc while held = cancel
    hk._handle(S, 0); hk._handle(C, 0)
    time.sleep(0.2)
    assert hits == ["press", "release"], hits
    assert hk.take_cancel() is True and hk.take_cancel() is False
    hk._handle(C, 1); hk._handle(A, 1); hk._handle(V, 1)
    time.sleep(0.2)
    assert hits[-1] == "paste_last", hits
    # space alone never triggers
    hits.clear(); hk._handle(C, 0); hk._handle(A, 0); hk._handle(V, 0)
    hk._handle(S, 1); hk._handle(S, 0); time.sleep(0.1)
    assert hits == []


def test_platform_guard_allows_linux():
    from personal_whisper.platform_guard import check_platform
    check_platform()  # must not sys.exit on Linux


def test_pid_alive():
    from personal_whisper.app import _is_pid_alive
    assert _is_pid_alive(os.getpid())
    assert not _is_pid_alive(999999)


if __name__ == "__main__":
    import inspect
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and inspect.isfunction(fn):
            try:
                fn()
                print("PASS", name)
            except Exception as e:
                fails += 1
                print("FAIL", name, repr(e))
    sys.exit(1 if fails else 0)
