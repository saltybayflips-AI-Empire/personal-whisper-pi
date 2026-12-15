"""macOS checks that run without a person at the Mac (e.g. over SSH).

    ./venv/bin/python tests/test_mac.py
"""
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_platform_guard_allows_mac():
    from personal_whisper.platform_guard import check_platform
    check_platform()  # would sys.exit on an unsupported platform


def test_default_model():
    import platform
    from personal_whisper.config import _gpu_aware_default_model
    want = "small.en" if platform.machine() == "arm64" else "base.en"
    assert _gpu_aware_default_model() == want


def test_clipboard_roundtrip():
    from personal_whisper import mac_desktop as md
    old = md.read_clipboard()
    try:
        assert md.copy_to_clipboard("Personal Whisper clipboard test 123")
        assert md.read_clipboard() == "Personal Whisper clipboard test 123"
    finally:
        md.copy_to_clipboard(old)


def test_paste_text_sets_clipboard_presses_cmd_v_and_restores():
    from personal_whisper import mac_desktop as md
    import personal_whisper.auto_paste as ap
    seen = []
    real = md.send_paste_keys
    md.send_paste_keys = lambda: (seen.append(md.read_clipboard()), True)[1]
    md.copy_to_clipboard("previous clipboard")
    try:
        ap.paste_text("Hello Brad, this is a test.")
    finally:
        md.send_paste_keys = real
    assert seen == ["Hello Brad, this is a test."], seen
    assert md.read_clipboard() == "previous clipboard"  # restored


def test_hotkey_state_machine_mac_key_names():
    from pynput import keyboard
    from personal_whisper.hotkey_listener import HotkeyListener
    ev = []
    hk = HotkeyListener(on_press=lambda: ev.append("press"),
                        on_release=lambda: ev.append("release"))
    hk._on_key_press(keyboard.Key.ctrl)      # macOS left Control
    hk._on_key_press(keyboard.Key.space)
    time.sleep(0.1)
    hk._on_key_release(keyboard.Key.space)
    hk._on_key_release(keyboard.Key.ctrl)
    time.sleep(0.1)
    assert ev == ["press", "release"], ev


def test_darwin_intercept_swallows_only_ctrl_space():
    import Quartz
    from personal_whisper.hotkey_listener import HotkeyListener
    hk = HotkeyListener()

    def ev(code, flags):
        e = Quartz.CGEventCreateKeyboardEvent(None, code, True)
        Quartz.CGEventSetFlags(e, flags)
        return e
    assert hk._darwin_intercept(Quartz.kCGEventKeyDown, ev(49, 0x40000)) is None  # ctrl+space
    assert hk._darwin_intercept(Quartz.kCGEventKeyDown, ev(49, 0)) is not None    # plain space
    assert hk._darwin_intercept(Quartz.kCGEventKeyDown, ev(0, 0x40000)) is not None  # ctrl+a


def test_autostart_plist_valid():
    from personal_whisper import mac_desktop as md
    home = tempfile.mkdtemp()
    old = os.environ.get("HOME")
    os.environ["HOME"] = home
    try:
        assert md.enable_autostart()
        p = md._agent_path()
        assert p.startswith(home) and os.path.exists(p)
        assert subprocess.run(["plutil", "-lint", p], capture_output=True).returncode == 0
        from personal_whisper import startup
        assert startup.is_in_startup()
        assert startup.remove_from_startup() and not os.path.exists(p)
    finally:
        os.environ["HOME"] = old


def test_foreground_context_shape():
    from personal_whisper.auto_paste import get_foreground_context
    pid, name, title = get_foreground_context()
    assert isinstance(pid, int) and isinstance(name, str)


def test_doctor_runs():
    from personal_whisper import mac_desktop as md
    lines = md.doctor()
    assert lines and lines[0].startswith("macOS")
    print("\n".join(lines))


if __name__ == "__main__":
    fails = 0
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as e:
                fails += 1
                print(f"FAIL {name}: {e!r}")
    print("ALL PASS" if not fails else f"{fails} FAILED")
    sys.exit(1 if fails else 0)
