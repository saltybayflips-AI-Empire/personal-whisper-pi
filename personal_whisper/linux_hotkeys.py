"""
Linux global hotkey for Personal Whisper — reads the keyboard straight from
/dev/input with python-evdev, so hold-to-talk works on Wayland (Pi OS
Bookworm's default) where normal apps can't see global keys, and on X11.

Needs the user in the `input` group once:
    sudo usermod -aG input $USER     (then log out and back in)

Same public surface as hotkey_listener.HotkeyListener so app.py doesn't care
which one it got: start(), stop(), update_hotkey(), suppress_briefly(),
take_cancel().

No key suppression: the held Space still reaches the focused app as
Ctrl+Space, which almost every Linux app ignores. If it bothers you, pick a
key nothing uses (e.g. hotkey_modifier "ctrl", hotkey_key "f9") in
~/.personal_whisper/config.json.

pick_hotkey_listener() falls back to the pynput listener (X11 only) when
evdev isn't installed or no keyboard is readable.
"""

from __future__ import annotations

import os
import select
import threading
import time
from typing import Callable, Optional

try:
    import evdev
    from evdev import ecodes
except Exception:  # not installed / not Linux
    evdev = None
    ecodes = None


_MOD_CODES = {
    "ctrl":  ("KEY_LEFTCTRL", "KEY_RIGHTCTRL"),
    "alt":   ("KEY_LEFTALT", "KEY_RIGHTALT"),
    "shift": ("KEY_LEFTSHIFT", "KEY_RIGHTSHIFT"),
    "win":   ("KEY_LEFTMETA", "KEY_RIGHTMETA"),
}


def _codes(names) -> set[int]:
    return {getattr(ecodes, n) for n in names if hasattr(ecodes, n)}


def _mod_name(spec: str) -> Optional[str]:
    s = spec.strip().lower()
    if s in ("ctrl", "control") or s.startswith("ctrl"):
        return "ctrl"
    if s in ("alt", "menu") or s.startswith("alt"):
        return "alt"
    if s.startswith("shift"):
        return "shift"
    if s in ("win", "super", "cmd", "meta"):
        return "win"
    return None


def _key_code(name: str) -> Optional[int]:
    n = name.strip().upper()
    if not n:
        return None
    return getattr(ecodes, f"KEY_{n}", None)


def _parse_combo(spec: str):
    if not spec:
        return None
    mods, key = set(), None
    for part in (p for p in spec.split("+") if p.strip()):
        m = _mod_name(part)
        if m:
            mods.add(m)
        else:
            key = _key_code(part)
    if key is None or not mods:
        return None
    return frozenset(mods), key


def keyboards() -> list:
    """Readable input devices that have a Space key (i.e. real keyboards)."""
    if evdev is None:
        return []
    found = []
    for path in evdev.list_devices():
        try:
            dev = evdev.InputDevice(path)
            keys = dev.capabilities().get(ecodes.EV_KEY, [])
            if ecodes.KEY_SPACE in keys and ecodes.KEY_A in keys:
                found.append(dev)
            else:
                dev.close()
        except (PermissionError, OSError):
            continue
    return found


class EvdevHotkeyListener:
    def __init__(self, modifier="ctrl", key="space", on_press=None,
                 on_release=None, on_paste_last=None, on_copy_last=None,
                 paste_last_combo="", copy_last_combo=""):
        self._on_press = on_press
        self._on_release = on_release
        self._on_paste_last = on_paste_last
        self._on_copy_last = on_copy_last
        self._paste_combo = _parse_combo(paste_last_combo)
        self._copy_combo = _parse_combo(copy_last_combo)
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._devices: list = []
        self._down: set[int] = set()
        self._active = False
        self._cancel = False
        self._suppressed_until = 0.0
        self._set_combo(modifier, key)

    # ── config ──
    def _set_combo(self, modifier: str, key: str):
        m = _mod_name(modifier) or "ctrl"
        self._mod_codes = _codes(_MOD_CODES[m])
        self._target = _key_code(key) or ecodes.KEY_SPACE
        self._mod_codes_by_name = {n: _codes(c) for n, c in _MOD_CODES.items()}

    def update_hotkey(self, modifier: str, key: str):
        with self._lock:
            self._set_combo(modifier, key)
            self._active = False

    def suppress_briefly(self, duration: float = 0.3):
        self._suppressed_until = time.time() + duration

    def take_cancel(self) -> bool:
        v, self._cancel = self._cancel, False
        return v

    # ── state ──
    def _mods_held(self) -> set[str]:
        return {n for n, cs in self._mod_codes_by_name.items() if self._down & cs}

    def _combo_now(self) -> bool:
        return bool(self._down & self._mod_codes) and self._target in self._down

    @staticmethod
    def _fire(cb):
        if cb:
            threading.Thread(target=cb, daemon=True).start()

    def _handle(self, code: int, value: int):
        # value: 1 = down, 0 = up, 2 = autorepeat (ignored)
        if value == 2:
            return
        if value == 1:
            self._down.add(code)
        else:
            self._down.discard(code)

        with self._lock:
            if value == 1 and code == ecodes.KEY_ESC and self._active:
                self._cancel = True
            if value == 1 and time.time() >= self._suppressed_until:
                held = self._mods_held()
                for combo, cb in ((self._paste_combo, self._on_paste_last),
                                  (self._copy_combo, self._on_copy_last)):
                    if combo and code == combo[1] and held == set(combo[0]):
                        self._fire(cb)
                        return
            now = self._combo_now()
            if now and not self._active:
                if time.time() < self._suppressed_until:
                    return
                self._active = True
                self._cancel = False
                self._fire(self._on_press)
            elif self._active and not now:
                self._active = False
                self._fire(self._on_release)

    def _loop(self):
        fds = {d.fd: d for d in self._devices}
        while not self._stop.is_set() and fds:
            try:
                r, _, _ = select.select(list(fds), [], [], 0.5)
            except (OSError, ValueError):
                break
            for fd in r:
                dev = fds.get(fd)
                try:
                    for ev in dev.read():
                        if ev.type == ecodes.EV_KEY:
                            self._handle(ev.code, ev.value)
                except (OSError, BlockingIOError):
                    # keyboard unplugged — drop it, keep the rest
                    fds.pop(fd, None)

    def start(self):
        self._devices = keyboards()
        if not self._devices:
            raise RuntimeError("no readable keyboard in /dev/input "
                               "(add yourself to the 'input' group)")
        names = ", ".join(d.name for d in self._devices)
        print(f"[Hotkey] evdev listening on: {names}", flush=True)
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        for d in self._devices:
            try:
                d.close()
            except Exception:
                pass
        self._devices = []


def pick_hotkey_listener(**kwargs):
    """evdev listener when possible; else the original pynput one (X11)."""
    if evdev is not None and os.environ.get("PW_HOTKEY_BACKEND", "") != "pynput":
        probe = keyboards()
        for d in probe:
            d.close()
        if probe:
            return EvdevHotkeyListener(**kwargs)
        print("[Hotkey] evdev installed but no keyboard is readable — "
              "run: sudo usermod -aG input $USER (then log out/in). "
              "Falling back to pynput (works on X11 only).", flush=True)
    else:
        print("[Hotkey] using pynput (X11 only). For Wayland: pip install evdev",
              flush=True)
    from personal_whisper.hotkey_listener import HotkeyListener
    return HotkeyListener(**kwargs)
