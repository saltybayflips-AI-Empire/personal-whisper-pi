"""
Global hotkey listener for Personal Whisper.
Detects hold-to-talk (Ctrl+Space by default) from any application.

Uses a set-based approach to track which keys are currently held,
avoiding state corruption from synthetic keystrokes (like Ctrl+V paste).
"""

import sys
import threading
import time
from typing import Callable, Optional
try:
    from pynput import keyboard
except Exception as _pynput_err:  # Linux with no X display (pure Wayland)
    # linux_hotkeys.EvdevHotkeyListener is used there instead.
    keyboard = None
    _PYNPUT_ERROR = _pynput_err


# Windows message types for the low-level keyboard hook.
_WM_KEYDOWN = (0x0100, 0x0104)   # WM_KEYDOWN, WM_SYSKEYDOWN
_WM_KEYUP = (0x0101, 0x0105)     # WM_KEYUP, WM_SYSKEYUP

# Modifier virtual-key -> canonical name, for tracking which modifiers are held
# when matching the secondary recovery shortcuts (paste-last / copy-last).
_MODIFIER_VK_NAME = {
    0x11: "ctrl", 0xA2: "ctrl", 0xA3: "ctrl",
    0x12: "alt",  0xA4: "alt",  0xA5: "alt",
    0x10: "shift", 0xA0: "shift", 0xA1: "shift",
    0x5B: "win",  0x5C: "win",
}
_VK_ESCAPE = 0x1B


def _parse_combo(spec: str):
    """Parse a combo like 'ctrl+alt+v' into (frozenset({'ctrl','alt'}), vk_of_V).
    Returns None for empty/invalid specs (combo disabled)."""
    if not spec:
        return None
    mods: set[str] = set()
    key_vk = None
    for part in (p.strip().lower() for p in spec.split("+") if p.strip()):
        if part in ("ctrl", "control"):
            mods.add("ctrl")
        elif part in ("alt", "menu"):
            mods.add("alt")
        elif part == "shift":
            mods.add("shift")
        elif part in ("win", "super", "cmd", "meta"):
            mods.add("win")
        elif len(part) == 1 and part.isalnum():
            key_vk = ord(part.upper())
    if key_vk is None or not mods:
        return None
    return (frozenset(mods), key_vk)


class HotkeyListener:
    """
    Listens for a global hold-to-talk hotkey.
    Fires on_press when the combo is first held, on_release when broken.
    """

    def __init__(
        self,
        modifier: str = "ctrl",
        key: str = "space",
        on_press: Optional[Callable] = None,
        on_release: Optional[Callable] = None,
        on_paste_last: Optional[Callable] = None,
        on_copy_last: Optional[Callable] = None,
        paste_last_combo: str = "",
        copy_last_combo: str = "",
    ):
        self._modifier_name = modifier.lower()
        self._key_name = key.lower()
        self._on_press = on_press
        self._on_release = on_release
        # Secondary recovery shortcuts (all additive — they never touch the
        # main hold-to-talk detection). Esc-while-recording sets a cancel flag
        # the app consumes on release; paste-last / copy-last fire their combos.
        self._on_paste_last = on_paste_last
        self._on_copy_last = on_copy_last
        self._paste_last_combo = _parse_combo(paste_last_combo)
        self._copy_last_combo = _parse_combo(copy_last_combo)
        self._mods_down: set[str] = set()    # modifiers currently held (for combos)
        self._cancel_requested = False        # Esc pressed during a recording
        self._listener: "Optional[keyboard.Listener]" = None
        self._hotkey_active = False
        self._lock = threading.Lock()
        self._suppressed_until = 0  # timestamp: ignore events until this time
        self._current_keys = set()  # track all currently held keys
        # Windows key-suppression state (see _win32_event_filter). Tracks the
        # modifier's raw key state independently of _current_keys because the
        # filter runs BEFORE on_press updates that set.
        self._raw_mod_down = False
        self._mod_vks: set[int] = set()
        self._target_vk: Optional[int] = None
        self._compute_vks()

    def _compute_vks(self):
        """Map the configured modifier+key to Windows virtual-key codes so the
        low-level hook can recognise (and suppress) them. No-op data on
        non-Windows; the filter is only wired up on Windows anyway."""
        mod = self._modifier_name
        if mod.startswith("ctrl"):
            self._mod_vks = {0x11, 0xA2, 0xA3}      # CONTROL, L/R CONTROL
        elif mod.startswith("alt"):
            self._mod_vks = {0x12, 0xA4, 0xA5}      # MENU (alt), L/R MENU
        elif mod.startswith("shift"):
            self._mod_vks = {0x10, 0xA0, 0xA1}      # SHIFT, L/R SHIFT
        else:
            self._mod_vks = set()

        specials = {"space": 0x20, "tab": 0x09, "enter": 0x0D}
        for i in range(1, 13):
            specials[f"f{i}"] = 0x70 + (i - 1)       # VK_F1..VK_F12
        k = self._key_name
        if k in specials:
            self._target_vk = specials[k]
        elif len(k) == 1:
            self._target_vk = ord(k.upper())
        else:
            self._target_vk = None

    def _is_modifier(self, key) -> bool:
        """Check if the given key matches our configured modifier."""
        # macOS reports the LEFT modifiers as plain Key.ctrl / Key.alt /
        # Key.shift (not ctrl_l ...), so accept both spellings.
        if self._modifier_name.startswith("ctrl"):
            return key in (keyboard.Key.ctrl, keyboard.Key.ctrl_l, keyboard.Key.ctrl_r)
        elif self._modifier_name.startswith("alt"):
            return key in (keyboard.Key.alt, keyboard.Key.alt_l, keyboard.Key.alt_r)
        elif self._modifier_name.startswith("shift"):
            return key in (keyboard.Key.shift, keyboard.Key.shift_l, keyboard.Key.shift_r)
        return False

    def _is_target_key(self, key) -> bool:
        """Check if the given key matches our configured target key."""
        special = {
            "space": keyboard.Key.space,
            "tab": keyboard.Key.tab,
            "enter": keyboard.Key.enter,
        }
        # Add function keys
        for i in range(1, 13):
            special[f"f{i}"] = getattr(keyboard.Key, f"f{i}")

        if self._key_name in special:
            return key == special[self._key_name]

        # Character key
        if hasattr(key, "char") and key.char:
            return key.char.lower() == self._key_name
        return False

    def _modifier_held(self) -> bool:
        """Check if any matching modifier is in the current key set."""
        for k in self._current_keys:
            if self._is_modifier(k):
                return True
        return False

    def _target_held(self) -> bool:
        """Check if the target key is in the current key set."""
        for k in self._current_keys:
            if self._is_target_key(k):
                return True
        return False

    def suppress_briefly(self, duration: float = 0.3):
        """Ignore hotkey events for a short time (used during paste)."""
        self._suppressed_until = time.time() + duration

    def take_cancel(self) -> bool:
        """Return True (once) if Esc was pressed during the current recording.
        The app calls this on release to decide whether to discard the dictation."""
        v = self._cancel_requested
        self._cancel_requested = False
        return v

    def _combo_active(self, combo, vk) -> bool:
        """True iff this keydown completes a secondary combo — all of its
        modifiers are currently held and vk is its trigger key."""
        if not combo:
            return False
        mods, key_vk = combo
        return vk == key_vk and mods <= self._mods_down

    @staticmethod
    def _fire(cb) -> None:
        if cb:
            threading.Thread(target=cb, daemon=True).start()

    def _begin_hotkey(self):
        """Mark the hotkey active and fire on_press once (thread-safe)."""
        with self._lock:
            if not self._hotkey_active:
                self._hotkey_active = True
                self._cancel_requested = False   # fresh recording — clear stale cancel
                if self._on_press:
                    threading.Thread(target=self._on_press, daemon=True).start()

    def _end_hotkey(self):
        """Mark the hotkey inactive and fire on_release once (thread-safe)."""
        with self._lock:
            if self._hotkey_active:
                self._hotkey_active = False
                if self._on_release:
                    threading.Thread(target=self._on_release, daemon=True).start()

    def _win32_event_filter(self, msg, data):
        """Windows: BOTH detect the hotkey AND stop its target key from leaking
        into the focused app.

        HOW PYNPUT SUPPRESSION ACTUALLY WORKS (learned the hard way):
        pynput's win32 hook suppresses an event system-wide ONLY when
        listener.suppress_event() is called — which works by RAISING an
        internal exception that propagates back to the OS hook proc (it then
        returns 1, blocking the key). Returning False from this filter does
        NOT suppress system-wide; it merely stops the event reaching the
        Python callbacks. (Both earlier attempts failed: one returned False;
        and a try/except in here silently SWALLOWED the suppression exception.)

        So: we decide inside the guarded block, then raise the suppression
        OUTSIDE the try/except so it can reach the hook. And because a
        suppressed key never reaches on_press/on_release, detection must
        happen right here.

        Rules:
          - Modifier (Ctrl): track raw down/up; NEVER suppress (other Ctrl
            shortcuts must keep working). Releasing it ends an active hotkey.
          - Target key (Space) while modifier held or active: suppress it
            (and its key-repeat) and drive on_press/on_release.
          - Space with no modifier and not recording: normal typing — pass.
          - Everything else: pass.
        """
        should_suppress = False
        try:
            vk = data.vkCode
            is_down = msg in _WM_KEYDOWN
            is_up = msg in _WM_KEYUP

            # During the paste window we inject our own Ctrl+V — don't react.
            if time.time() < self._suppressed_until:
                return True

            # Track held modifiers for the secondary combos (additive — this
            # only feeds paste-last/copy-last matching; the main hotkey uses
            # self._raw_mod_down below, which is untouched).
            mod_name = _MODIFIER_VK_NAME.get(vk)
            if mod_name is not None:
                if is_down:
                    self._mods_down.add(mod_name)
                elif is_up:
                    self._mods_down.discard(mod_name)
                # fall through — the existing modifier handling still runs

            if vk in self._mod_vks:
                if is_down:
                    self._raw_mod_down = True
                elif is_up:
                    self._raw_mod_down = False
                    self._end_hotkey()   # releasing Ctrl ends recording
                return True              # never suppress the modifier

            if self._target_vk is not None and vk == self._target_vk:
                if is_down and (self._raw_mod_down or self._hotkey_active):
                    self._begin_hotkey()
                    should_suppress = True
                elif is_up and self._hotkey_active:
                    self._end_hotkey()
                    should_suppress = True
                else:
                    return True          # normal space typing
            else:
                # Secondary shortcuts (additive). Esc cancels an in-progress
                # dictation; configured combos fire paste-last / copy-last.
                # Anything else passes straight through.
                if is_down and vk == _VK_ESCAPE and self._hotkey_active:
                    self._cancel_requested = True
                    should_suppress = True
                elif is_down and self._combo_active(self._paste_last_combo, vk):
                    self._fire(self._on_paste_last)
                    should_suppress = True
                elif is_down and self._combo_active(self._copy_last_combo, vk):
                    self._fire(self._on_copy_last)
                    should_suppress = True
                else:
                    return True          # any other key
        except Exception:
            return True  # a filter error must never break keyboard input

        # Suppress OUTSIDE the try/except: suppress_event() raises pynput's
        # SuppressException, which MUST propagate to the OS hook to actually
        # block the key. If it were inside the try above, our own `except`
        # would swallow it and nothing would be suppressed (the original bug).
        if should_suppress and self._listener is not None:
            self._listener.suppress_event()
        return True

    def _on_key_press(self, key):
        """Handle key press events.

        On Windows the win32 filter is the authoritative detector+suppressor,
        so this callback must NOT also detect the hotkey (it would double-fire
        and, since the suppressed Space never arrives here anyway, couldn't
        see the combo). It stays the detector on macOS/Linux, where there's no
        filter and no key suppression.
        """
        if sys.platform == "win32":
            return

        # Ignore events during suppression window (e.g. while pasting)
        if time.time() < self._suppressed_until:
            return

        self._current_keys.add(key)

        # Check if both modifier + target are held
        if self._modifier_held() and self._target_held():
            with self._lock:
                if not self._hotkey_active:
                    self._hotkey_active = True
                    if self._on_press:
                        threading.Thread(target=self._on_press, daemon=True).start()

    def _on_key_release(self, key):
        """Handle key release events. (Windows uses the filter instead.)"""
        if sys.platform == "win32":
            return

        self._current_keys.discard(key)

        # If hotkey was active and either key was released, trigger release
        if self._hotkey_active:
            if not (self._modifier_held() and self._target_held()):
                with self._lock:
                    if self._hotkey_active:
                        self._hotkey_active = False
                        if self._on_release:
                            threading.Thread(target=self._on_release, daemon=True).start()

    def start(self):
        """Start listening for the global hotkey."""
        kwargs = dict(
            on_press=self._on_key_press,
            on_release=self._on_key_release,
        )
        # win32_event_filter only exists on the Windows pynput backend; it's
        # what lets us suppress the target key from reaching other apps. On
        # macOS/Linux we skip it (the leak fix there would use a different
        # mechanism).
        if sys.platform == "win32":
            kwargs["win32_event_filter"] = self._win32_event_filter
            # Startup marker so the log definitively shows this build has the
            # key-suppression fix (helps confirm a machine actually updated).
            print(f"[Hotkey] key-suppression filter active "
                  f"(modifier={self._modifier_name}, key={self._key_name})",
                  flush=True)
        if sys.platform == "darwin":
            kwargs["darwin_intercept"] = self._darwin_intercept
            print(f"[Hotkey] macOS key-suppression active "
                  f"(modifier={self._modifier_name}, key={self._key_name})",
                  flush=True)
        if keyboard is None:
            raise RuntimeError(
                "No way to read the hotkey: pynput needs an X display "
                f"({_PYNPUT_ERROR}). On Wayland install evdev and join the "
                "'input' group: sudo usermod -aG input $USER")
        self._listener = keyboard.Listener(**kwargs)
        self._listener.daemon = True
        self._listener.start()

    # macOS virtual key codes for the target keys we can swallow.
    _MAC_KEYCODES = {"space": 49, "tab": 48, "enter": 36}
    # CGEventFlags masks for the modifier.
    _MAC_FLAGS = {"ctrl": 0x40000, "alt": 0x80000, "shift": 0x20000}

    def _darwin_intercept(self, event_type, event):
        """Swallow the target key (Space) while the modifier is held, so
        Ctrl+Space doesn't also type a space / switch input source in the app
        you're dictating into. Everything else passes through untouched."""
        try:
            import Quartz
            code = self._MAC_KEYCODES.get(self._key_name)
            mask = next((v for k, v in self._MAC_FLAGS.items()
                         if self._modifier_name.startswith(k)), None)
            if code is None or mask is None:
                return event
            if event_type in (Quartz.kCGEventKeyDown, Quartz.kCGEventKeyUp):
                kc = Quartz.CGEventGetIntegerValueField(
                    event, Quartz.kCGKeyboardEventKeycode)
                if kc == code and (Quartz.CGEventGetFlags(event) & mask):
                    return None
        except Exception:
            pass
        return event

    def stop(self):
        """Stop the hotkey listener."""
        if self._listener:
            self._listener.stop()
            self._listener = None

    def update_hotkey(self, modifier: str, key: str):
        """Change the hotkey combination. Requires restart of listener."""
        was_running = self._listener is not None
        if was_running:
            self.stop()
        self._modifier_name = modifier.lower()
        self._key_name = key.lower()
        self._current_keys.clear()
        self._hotkey_active = False
        self._raw_mod_down = False
        self._compute_vks()
        if was_running:
            self.start()
