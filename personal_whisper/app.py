"""
Main application controller for Personal Whisper.
Wires together: audio capture, transcription, formatting, hotkey, paste, and GUI.
"""

import ctypes
import os
import sys
import threading
try:
    import winsound
except ImportError:  # Linux / Raspberry Pi
    winsound = None
from typing import Optional
from PyQt6.QtWidgets import QApplication, QSystemTrayIcon, QMenu
from PyQt6.QtGui import QAction, QIcon
from PyQt6.QtCore import QTimer

import re as _re

def _smooth_concat_chunks(chunks: list[str]) -> str:
    """Join streamed Whisper chunks while smoothing out boundary artifacts.

    Pure ' '.join leaves stray dashes and capitalized fragments at chunk
    seams because Whisper, transcribing an incomplete 6-second clip in
    isolation, often ends its segment with "-" (mid-word cut) and the
    next chunk begins as if it's a new sentence. Real samples from
    production:
      "now I can tell when- Stuff is stale"
      "And it sounds like- I think you've got"
    The "- " is the boundary, not a real em-dash the speaker meant.

    Smoothing rules (applied to every chunk EXCEPT the last):
      - Strip trailing whitespace, then strip trailing "-" or "—" only.
        Those are Whisper's artifact when it cuts mid-word; "," and ";"
        on a boundary are often legitimate pauses the speaker meant,
        so we leave them.
      - Keep ".", "!", "?", ",", ";" intact — those are real punctuation.
      - If a non-final chunk ends with NO punctuation AND the next
        chunk's first word is capitalized (and followed by a lowercase
        letter), lowercase that first word — Whisper guessed it was a
        new sentence but it isn't. Standalone "I" never matches this
        because it isn't followed by a lowercase letter.

    Each chunk also gets its leading/trailing whitespace trimmed.
    """
    pieces: list[str] = []
    nonempty = [c.strip() for c in chunks if c and c.strip()]
    if not nonempty:
        return ""
    for i, chunk in enumerate(nonempty):
        is_last = (i == len(nonempty) - 1)
        if not is_last:
            # Strip trailing dashes — Whisper's artifact for mid-word cuts.
            # Leave "," / ";" alone since they're often legitimate pauses
            # the user intended.
            chunk = _re.sub(r'[-—]+\s*$', '', chunk).rstrip()
            # If a non-final chunk ends without sentence-ending punctuation
            # AND the next chunk starts with a capital followed by a
            # lowercase letter, that capital is Whisper's "new sentence"
            # guess — undo it. Standalone "I" never matches because it
            # isn't followed by a lowercase letter.
            next_chunk = nonempty[i + 1]
            m = _re.match(r'^([A-Z])([a-z])', next_chunk)
            if m and not chunk.endswith(('.', '!', '?', ':', ',', ';')):
                # mutate the NEXT chunk in-place inside nonempty so the
                # change is visible on its iteration
                nonempty[i + 1] = m.group(1).lower() + next_chunk[1:]
        pieces.append(chunk)
    # Single space between pieces; collapse any incidental double spaces.
    joined = " ".join(pieces)
    return _re.sub(r'\s{2,}', ' ', joined).strip()


from personal_whisper.audio_capture import AudioCapture
from personal_whisper.transcriber import Transcriber
from personal_whisper.text_formatter import SmartFormatter
from personal_whisper.auto_paste import (
    paste_text, get_foreground_hwnd, get_foreground_context,
    get_focused_control_text,
)
from personal_whisper.hotkey_listener import HotkeyListener
if sys.platform.startswith("linux"):
    # evdev reader: works on Wayland (Pi OS default) and X11
    from personal_whisper.linux_hotkeys import pick_hotkey_listener as HotkeyListener  # noqa: F811
from personal_whisper.config import load_config, save_config
from personal_whisper.dictation_log import log_dictation as _log_dictation
from personal_whisper.llm_client import LLMClient, ensure_ollama_running
from personal_whisper.ai_cleanup import clean_dictation
from personal_whisper.gui import (
    SignalBridge, FloatingIndicator, SettingsWindow, TranscriptionHistory,
    FeedbackDialog,
    create_circle_icon, COLORS,
)


class PersonalWhisperApp:
    """Main application orchestrator."""

    def __init__(self):
        self.config = load_config()
        # Own taskbar identity + icon. Without an explicit AppUserModelID,
        # Windows groups pythonw.exe's windows under Python/IDLE and shows
        # the Python icon instead of icon.ico. Must be set before any window.
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "SaltyBayFlips.PersonalWhisper")
        except Exception:
            pass
        self.qt_app = QApplication(sys.argv)
        self.qt_app.setQuitOnLastWindowClosed(False)
        _icon_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "icon.ico")
        if os.path.exists(_icon_path):
            self.qt_app.setWindowIcon(QIcon(_icon_path))

        # Core modules
        self.audio = AudioCapture(
            preroll_ms=int(self.config.get("preroll_ms", 350)))
        # Open the persistent mic stream NOW so the first hotkey press
        # records instantly — device init used to cost 100-300ms of lost
        # speech at the start of every dictation (and all of it on very
        # short ones). Best-effort: if no mic is present yet, the stream
        # opens lazily on the first press instead.
        try:
            self.audio.open()
        except Exception as _mic_err:
            print(f"[App] Mic stream will open on first use: {_mic_err}", flush=True)
        self.transcriber = Transcriber(
            model_size=self.config["model_size"],
            language=self.config["language"],
            device=self.config.get("device", "auto"),
            compute_type=self.config.get("compute_type", "int8"),
        )
        self.formatter = SmartFormatter(
            remove_fillers=self.config["remove_fillers"],
            apply_voice_commands=self.config["apply_voice_commands"],
            smart_capitalize=self.config["smart_capitalize"],
            format_numbers=self.config["format_numbers"],
        )

        # AI cleanup client (optional; off by default). If enabled, after the
        # rule-based formatter runs we send the text to an LLM for a polish
        # pass — fixes proper-noun casing, leading hallucinations, mishears
        # like "Clark Time" -> "Claude Code" that the formatter can't reason
        # about without context. _build_ai_client() returns None when the
        # config is incomplete OR when the provider isn't reachable; the
        # dictation path checks for None and skips cleanup gracefully.
        self.ai_client: LLMClient | None = self._build_ai_client()

        # GUI components (must be created before connecting signals)
        self.indicator = FloatingIndicator()
        self.history_window = TranscriptionHistory()
        self.settings_window = SettingsWindow(self.config)
        self.settings_window.settings_changed.connect(self._on_settings_changed)

        # Connect floating indicator actions
        self.indicator.left_clicked.connect(self._show_history)
        self.indicator.settings_requested.connect(self._show_settings)
        self.indicator.quit_requested.connect(self._quit)

        # Signal bridge for thread-safe UI updates
        self.signals = SignalBridge()
        self._connect_signals()

        # System tray
        self._setup_tray()

        # Hotkey listener
        self.hotkey = HotkeyListener(
            modifier=self.config.get("hotkey_modifier", "ctrl"),
            key=self.config.get("hotkey_key", "space"),
            on_press=self._on_hotkey_press,
            on_release=self._on_hotkey_release,
            on_paste_last=self._on_paste_last,
            on_copy_last=self._on_copy_last,
            paste_last_combo=self.config.get("shortcut_paste_last", ""),
            copy_last_combo=self.config.get("shortcut_copy_last", ""),
        )

        # Audio level forwarding
        self.audio.set_level_callback(
            lambda level: self.signals.audio_level.emit(level)
        )

        # Cooldown tracking to prevent duplicate triggers
        self._last_paste_time = 0
        self._is_busy = False
        self._last_formatted = ""   # last clean dictation, for paste-last/copy-last
        # Target-window context captured fresh on each Ctrl+Space press.
        # Initialized here so the AI cleanup callpath can always read
        # these via attribute access even before the first dictation.
        self._target_hwnd: int = 0
        self._target_app: str = ""
        self._target_title: str = ""
        self._target_focused_text: str = ""

        # Streaming transcription state. While the user is holding Ctrl+Space
        # a background worker periodically transcribes the audio captured so
        # far. On release we only have to transcribe the last chunk (since
        # the previous stream tick) instead of the entire recording — which
        # cuts the post-release wait for a 30s dictation from ~4s to ~1.5s.
        self._stream_thread: Optional[threading.Thread] = None
        self._stream_segments: list[str] = []
        self._stream_offset_samples: int = 0
        self._stream_stop_event: Optional[threading.Event] = None
        # Serializes faster-whisper transcribe calls — the streaming worker
        # and the final on-release transcribe must not run concurrently on
        # the same model. Plain mutex; transcribes are quick.
        self._whisper_lock = threading.Lock()

    def _connect_signals(self):
        """Connect thread-safe signals to UI updates."""
        self.signals.recording_started.connect(self._ui_recording_started)
        self.signals.recording_stopped.connect(self._ui_recording_stopped)
        self.signals.transcription_ready.connect(self._ui_transcription_ready)
        self.signals.transcription_error.connect(self._ui_transcription_error)
        self.signals.status_message.connect(self._ui_status_message)
        self.signals.audio_level.connect(self.indicator.set_audio_level)
        self.signals.model_status.connect(self._ui_model_status)

    def _setup_tray(self):
        """Create the system tray icon and menu."""
        self.tray_icon = QSystemTrayIcon(create_circle_icon(COLORS["accent"]), self.qt_app)

        menu = QMenu()
        history_action = QAction("Transcription History", menu)
        history_action.triggered.connect(self._show_history)
        menu.addAction(history_action)

        show_action = QAction("Settings", menu)
        show_action.triggered.connect(self._show_settings)
        menu.addAction(show_action)

        toggle_indicator = QAction("Toggle Indicator", menu)
        toggle_indicator.triggered.connect(self._toggle_indicator)
        menu.addAction(toggle_indicator)

        # One-click feedback with the scrubbed diagnostics attached — the
        # comp-tool lesson (7/22/26): troubleshooting a specific machine
        # should never depend on the user describing their environment.
        feedback_action = QAction("Send Feedback to KG...", menu)
        feedback_action.triggered.connect(self._show_feedback)
        menu.addAction(feedback_action)

        menu.addSeparator()

        quit_action = QAction("Quit", menu)
        quit_action.triggered.connect(self._quit)
        menu.addAction(quit_action)

        # Style the menu
        menu.setStyleSheet(f"""
            QMenu {{
                background-color: {COLORS['bg_card']};
                color: {COLORS['text_primary']};
                border: 1px solid {COLORS['border']};
                border-radius: 8px;
                padding: 4px;
                font-family: 'Segoe UI', sans-serif;
            }}
            QMenu::item {{
                padding: 8px 24px;
                border-radius: 4px;
            }}
            QMenu::item:selected {{
                background-color: {COLORS['accent']};
                color: {COLORS['bg_primary']};
            }}
        """)

        self.tray_icon.setContextMenu(menu)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self.tray_icon.setToolTip("Personal Whisper — Hold Ctrl+Space to dictate")
        self.tray_icon.show()

    def _on_tray_activated(self, reason):
        """Handle tray icon clicks."""
        if reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            self._show_settings()

    def _show_settings(self):
        """Show the settings window."""
        self.settings_window.show()
        self.settings_window.raise_()
        self.settings_window.activateWindow()

    def _show_history(self):
        """Show the transcription history window."""
        self.history_window.show()
        self.history_window.raise_()
        self.history_window.activateWindow()

    def _show_feedback(self):
        """Open the Send-Feedback dialog (note + scrubbed diagnostics →
        clipboard, one paste to KG in Slack)."""
        try:
            if getattr(self, "_feedback_dlg", None) is None:
                self._feedback_dlg = FeedbackDialog()
            self._feedback_dlg.show()
            self._feedback_dlg.raise_()
            self._feedback_dlg.activateWindow()
        except Exception as e:
            print(f"[App] Feedback dialog failed: {e}", flush=True)

    def _toggle_indicator(self):
        """Toggle the floating indicator visibility."""
        if self.indicator.isVisible():
            self.indicator.hide()
        else:
            self.indicator.show()

    # ─── Hotkey Callbacks (run in background threads) ────────────────────

    def _on_hotkey_press(self):
        """Called when Ctrl+Space is pressed (held down)."""
        import time as _time
        # Ignore if we're still busy with a previous transcription/paste
        if self._is_busy:
            print("[App] Ignoring press - still busy with previous dictation", flush=True)
            return
        # Cooldown: ignore if last paste was less than 1.5s ago
        if _time.time() - self._last_paste_time < 1.5:
            print("[App] Ignoring press - cooldown active", flush=True)
            return
        # Don't record if model isn't ready yet
        if not self.transcriber.is_loaded and not self.transcriber._loading:
            print("[App] Ignoring press - model not available", flush=True)
            self.signals.status_message.emit("Model not loaded")
            return

        # Snapshot the foreground window NOW so we can restore focus to it
        # at paste time. Transcription is async — by the time the paste fires,
        # the user may have clicked into a different window. Without this
        # snapshot the paste lands in whatever window currently has focus,
        # which is rarely what the user expected.
        # Also capture the target app + window title so we can pass them as
        # CONTEXT to the AI cleanup pass — a dictation into Slack should
        # be polished casual, one into Outlook should keep formal punctuation,
        # one into a terminal should not be reworded at all.
        self._target_hwnd, self._target_app, self._target_title = get_foreground_context()
        self._is_busy = True
        self.signals.recording_started.emit()

        # Start keeping audio IMMEDIATELY — before any slow context reads.
        # With the persistent stream this is just a flag flip + pre-roll
        # splice, so speech from the instant of the keypress (and ~350ms
        # before it) is captured. The WM_GETTEXT read below can block on a
        # busy target app; it used to run BEFORE the mic started, eating
        # the first word.
        self.audio.start_recording()

        # Read the focused control's existing text via WM_GETTEXT so the
        # LLM can tone-match the surrounding context (e.g. an email thread
        # the user is replying inside of). Best-effort: empty string when
        # the target is an Electron app that doesn't support WM_GETTEXT.
        self._target_focused_text = get_focused_control_text(max_chars=600)
        if self._target_focused_text:
            print(f"[App] Recording started... target=hwnd:{self._target_hwnd} "
                  f"app:{self._target_app!r} title:{self._target_title[:50]!r} "
                  f"focused_text={len(self._target_focused_text)} chars",
                  flush=True)
        else:
            print(f"[App] Recording started... target=hwnd:{self._target_hwnd} "
                  f"app:{self._target_app!r} title:{self._target_title[:60]!r}",
                  flush=True)

        # Streaming chunk-transcription is OFF by default. It transcribed each
        # 6s slice as an INDEPENDENT call and stitched them, injecting a hard
        # period at every chunk boundary — the #1 cause of choppy output. The
        # final text now comes from ONE whole-utterance transcribe on release
        # (see _on_hotkey_release), which gives Whisper full-utterance context.
        # Set config "use_streaming": true to restore the old chunked behaviour.
        self._stream_segments = []
        self._stream_offset_samples = 0
        self._stream_stop_event = None
        self._stream_thread = None
        if self.config.get("use_streaming", False):
            self._stream_stop_event = threading.Event()
            self._stream_thread = threading.Thread(
                target=self._stream_worker, daemon=True
            )
            self._stream_thread.start()
        # (recording already started above, before the context reads)

    # ─── Streaming transcription worker ─────────────────────────────────
    # Runs in a daemon thread while the user holds the hotkey. Every
    # _STREAM_CHUNK_SECONDS we grab the audio captured since the last
    # tick and transcribe it. Output segments accumulate in
    # self._stream_segments; the final on-release handler concatenates
    # them with the trailing chunk for the final paste.

    _STREAM_CHUNK_SECONDS = 6.0      # how often the worker wakes up
    _STREAM_MIN_CHUNK_SEC = 4.0      # below this, don't bother transcribing
    _SAMPLE_RATE = 16000

    def _stream_worker(self):
        stop_event = self._stream_stop_event
        if stop_event is None:
            return
        while not stop_event.is_set():
            # Sleep for the chunk interval, but bail early if release
            # happens mid-sleep. wait() returns True if the event was set,
            # False on timeout.
            if stop_event.wait(self._STREAM_CHUNK_SECONDS):
                return  # release happened — main thread handles the tail
            if not self.audio.is_recording:
                return

            chunk = self.audio.audio_since(self._stream_offset_samples)
            if chunk is None:
                continue
            chunk_seconds = len(chunk) / self._SAMPLE_RATE
            if chunk_seconds < self._STREAM_MIN_CHUNK_SEC:
                continue

            # Transcribe the new audio. Lock so we never collide with the
            # final on-release transcribe (faster-whisper doesn't support
            # concurrent transcribes on the same model).
            try:
                with self._whisper_lock:
                    text = self.transcriber.transcribe(chunk)
            except Exception as e:
                print(f"[stream] transcribe error: {e}", flush=True)
                continue

            if text:
                self._stream_segments.append(text.strip())
                print(f"[stream] chunk {chunk_seconds:.1f}s -> "
                      f"{len(text)} chars (total committed: {len(self._stream_segments)})",
                      flush=True)
            # Advance the offset by however much audio this chunk covered.
            self._stream_offset_samples += len(chunk)

    def _on_hotkey_release(self):
        """Called when Ctrl+Space is released."""
        # Only process release if we actually started recording
        if not self.audio.is_recording and not self._is_busy:
            return

        # Esc-cancel: if Esc was pressed during this recording, discard it
        # entirely — no transcription, no paste.
        if self.hotkey.take_cancel():
            if self._stream_stop_event is not None:
                self._stream_stop_event.set()
            self.audio.stop_recording(tail_ms=0)   # cancelled — no grace tail
            if self._stream_thread is not None:
                self._stream_thread.join(timeout=5.0)
                self._stream_thread = None
            self.signals.recording_stopped.emit()
            self.signals.status_message.emit("Cancelled")
            self._is_busy = False
            print("[App] Dictation cancelled (Esc).", flush=True)
            return

        # Signal the streaming worker to stop. We don't join here yet —
        # we'll do that AFTER stopping the audio stream, so it can't try
        # to grab one more chunk against an already-closed buffer.
        if self._stream_stop_event is not None:
            self._stream_stop_event.set()

        # GRACE TAIL: keep capturing ~300ms after key-release so the final
        # syllable (still sounding as the finger lifts) makes it into the
        # audio — people release ON the last word, not after it. This was
        # a top cause of clipped sentence endings.
        audio_data = self.audio.stop_recording(
            tail_ms=int(self.config.get("release_tail_ms", 300)))
        self.signals.recording_stopped.emit()

        # Now safely wait for the streaming worker to finish whatever
        # iteration it might be in the middle of. Quick — it's either
        # sleeping (returns immediately on event.set) or already exited.
        if self._stream_thread is not None:
            self._stream_thread.join(timeout=10.0)
            self._stream_thread = None

        if audio_data is None or len(audio_data) < 1600:
            print("[App] No audio or too short, ignoring.", flush=True)
            self.signals.status_message.emit("Too short - hold longer")
            self._is_busy = False
            return

        duration = len(audio_data) / 16000
        print("[App] Captured {:.1f}s of audio".format(duration), flush=True)
        self._last_audio_duration = duration

        # ── Streaming finalize ──────────────────────────────────────
        # If the streaming worker committed any segments, only the TAIL
        # audio (from the worker's last offset to the end of the recording)
        # still needs transcribing. That's the perceived-latency win — for
        # a 30s dictation the worker has already done ~24s of transcribe
        # work in the background, and we only have to handle the last ~6s
        # synchronously after release.
        if self._stream_segments and self._stream_offset_samples < len(audio_data):
            tail = audio_data[self._stream_offset_samples:]
            tail_dur = len(tail) / self._SAMPLE_RATE
            print(f"[App] Streaming captured {len(self._stream_segments)} chunks; "
                  f"finalizing tail ({tail_dur:.1f}s)", flush=True)

            # Run the final tail transcribe in a background thread so the
            # UI thread isn't blocked. The callback merges streamed
            # segments with the tail text and continues into the normal
            # formatter / AI-cleanup / paste pipeline.
            def _finalize_with_stream():
                try:
                    with self._whisper_lock:
                        tail_text = self.transcriber.transcribe(tail) if tail_dur >= 0.2 else ''
                except Exception as e:
                    self._on_transcription_error(e)
                    return
                merged = _smooth_concat_chunks(self._stream_segments + [tail_text or ''])
                # _on_transcription_done already runs in a worker; calling
                # it directly here is fine — we're already in a worker.
                self._on_transcription_done(merged)
            threading.Thread(target=_finalize_with_stream, daemon=True).start()
        else:
            # Fast path — short dictation, no streaming committed yet.
            # Existing behavior: one transcribe on the full audio.
            self.transcriber.transcribe_async(
                audio_data,
                callback=self._on_transcription_done,
                error_callback=self._on_transcription_error,
            )

    def _resolve_app_profile(self) -> dict:
        """Resolve the per-app behaviour profile for the current dictation from
        the focused app's exe (or, for browsers, a site keyword in the window
        title). Returns {} when nothing matches (= global behaviour)."""
        profiles = self.config.get("app_profiles") or {}
        app = (getattr(self, "_target_app", "") or "").lower()
        title = (getattr(self, "_target_title", "") or "").lower()
        if app in profiles:
            return profiles.get(app) or {}
        if app in {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe",
                   "chromium", "chromium-browse", "firefox", "firefox-esr"}:
            for key, prof in profiles.items():
                if not key.endswith(".exe") and key in title:
                    return prof or {}
        return {}

    def _on_transcription_done(self, raw_text):
        """Called when transcription completes (background thread)."""
        import time as _time

        if not raw_text or not raw_text.strip():
            self.signals.status_message.emit("No speech detected")
            self._is_busy = False
            # Log empty transcription so we can see how often Whisper returns nothing
            _log_dictation(
                raw_text="",
                formatted_text="",
                audio_duration_sec=getattr(self, "_last_audio_duration", None),
                flags={"empty_transcription": True},
            )
            return

        # Reload custom words + snippets in case the user edited them
        self.formatter.reload_custom_words()
        self.formatter.reload_snippets()

        # Resolve the per-app behaviour profile (terminal=verbatim, chat=no
        # trailing period, ...) from the app captured at press time.
        profile = self._resolve_app_profile()

        # Apply smart formatting (rule-based pass)
        formatted = self.formatter.process(raw_text, profile=profile)

        # Optional AI cleanup pass — fixes proper-noun casing, leading
        # hallucinations, brand mishears that the rule-based formatter can't
        # reason about without context. Off by default; opt-in via Settings.
        # Hard timeout in the cleanup module means dictation never blocks on
        # an unresponsive LLM. If cleanup fails for any reason, we keep the
        # rule-based output.
        ai_info = None
        if (self.config.get("ai_cleanup_enabled") and self.ai_client and formatted
                and not profile.get("verbatim")):
            from personal_whisper.config import get_config_dir as _ccd  # local import to avoid cycles
            from personal_whisper.transcriber import Transcriber as _T
            speech_profile = _T._SPEECH_PROFILE_PATH
            custom_words = _T._CUSTOM_WORDS_PATH
            cleaned, ai_info = clean_dictation(
                formatted,
                client=self.ai_client,
                speech_profile_path=speech_profile,
                custom_words_path=custom_words,
                timeout=float(self.config.get("ai_cleanup_timeout_sec", 4.0)),
                # App context captured at press time so the LLM can
                # tone-match (Slack vs Outlook vs terminal etc.).
                target_app=getattr(self, "_target_app", ""),
                target_title=getattr(self, "_target_title", ""),
                # Existing text in the focused control (when readable via
                # WM_GETTEXT) — gives the LLM the actual thread/document
                # the user is dictating INTO, so it can match register.
                focused_text=getattr(self, "_target_focused_text", ""),
            )
            if cleaned != formatted:
                print(f"[AI cleanup] '{formatted[:60]}' -> '{cleaned[:60]}'"
                      f"  ({ai_info.get('took_sec', 0):.1f}s)", flush=True)
                formatted = cleaned

        # Re-assert deterministic brand / mishear fixes AFTER the AI cleanup, so
        # a brand the dictionary fixed survives even if the LLM re-mangled it or
        # the cleanup was rejected — the user gets the corrected spelling either way.
        if formatted:
            formatted = self.formatter._apply_custom_words(formatted)

        # Audit log: capture what Whisper said vs what we ended up pasting,
        # plus a flag if the formatter dropped/changed the first word (the
        # most common source of phantom-word bugs).
        flags: dict = {}
        first_raw = raw_text.strip().split(None, 1)
        first_fmt = formatted.strip().split(None, 1) if formatted else []
        if first_raw and first_fmt and first_raw[0].lower() != first_fmt[0].lower():
            flags["first_word_changed"] = {
                "from": first_raw[0],
                "to":   first_fmt[0],
            }
        if raw_text and not formatted:
            flags["formatter_dropped_everything"] = True
        if ai_info:
            flags["ai_cleanup"] = ai_info

        _log_dictation(
            raw_text=raw_text,
            formatted_text=formatted or "",
            audio_duration_sec=getattr(self, "_last_audio_duration", None),
            flags=flags,
        )

        if formatted:
            # Cache the clean version (no leading space) for paste-last/copy-last.
            self._last_formatted = formatted
            # Add a leading space so consecutive dictations flow naturally
            # (unless this is the very first dictation)
            if self._last_paste_time > 0:
                formatted = " " + formatted

            self.signals.transcription_ready.emit(formatted)
            # Suppress hotkey during paste
            self.hotkey.suppress_briefly(1.0)
            # Restore focus to the window the user was on when they pressed
            # Ctrl+Space (captured in _on_hotkey_press) before pasting.
            paste_text(formatted,
                       target_hwnd=getattr(self, "_target_hwnd", 0),
                       clipboard_only=bool(self.config.get("clipboard_only", False)),
                       app_name=getattr(self, "_target_app", ""))
            self._last_paste_time = _time.time()

        self._is_busy = False
        print("[App] Ready for next dictation.", flush=True)

    def _on_transcription_error(self, error: Exception):
        """Called when transcription fails."""
        # CRITICAL: clear the busy flag FIRST. _on_hotkey_press hard-returns
        # while _is_busy is True, so leaving it set after an error silently
        # bricks the hotkey until the app is restarted. The empty/too-short
        # paths already reset it; this error path was the one gap.
        self._is_busy = False
        print(f"[App] TRANSCRIPTION ERROR: {error}", flush=True)
        import traceback
        traceback.print_exc()
        # Auto-refresh the scrubbed diagnostics file so a report is READY the
        # moment something breaks — the user just does tray → Send Feedback
        # to KG (one click, one paste). Comp-tool lesson, 7/22/26.
        try:
            from personal_whisper.diagnostics import write_diagnostics_file
            path = write_diagnostics_file()
            print(f"[App] Diagnostics ready: {path} — use tray menu "
                  f"'Send Feedback to KG' to copy + send it.", flush=True)
        except Exception:
            pass
        self.signals.transcription_error.emit(str(error))

    # ─── Recovery shortcuts ──────────────────────────────────────────────

    def _on_paste_last(self):
        """Re-paste the last dictation (recovery shortcut). Fired from the
        hotkey filter on the configured combo."""
        text = getattr(self, "_last_formatted", "") or ""
        if not text:
            self.signals.status_message.emit("No previous dictation")
            return
        # Suppress our own hook during the paste, and give the trigger-combo
        # modifiers (Ctrl+Alt) a moment to release before the synthetic Ctrl+V.
        self.hotkey.suppress_briefly(1.0)
        import time as _t
        _t.sleep(0.3)
        hwnd, app_name, _ = get_foreground_context()
        paste_text(text, target_hwnd=hwnd,
                   clipboard_only=bool(self.config.get("clipboard_only", False)),
                   app_name=app_name)
        self.signals.status_message.emit("Pasted last dictation")

    def _on_copy_last(self):
        """Copy the last dictation to the clipboard (recovery shortcut)."""
        text = getattr(self, "_last_formatted", "") or ""
        if not text:
            self.signals.status_message.emit("No previous dictation")
            return
        try:
            if sys.platform.startswith("linux"):
                from personal_whisper.linux_desktop import copy_to_clipboard
                copy_to_clipboard(text)
            elif sys.platform == "darwin":
                from personal_whisper.mac_desktop import copy_to_clipboard
                copy_to_clipboard(text)
            else:
                import pyperclip
                pyperclip.copy(text)
            self.signals.status_message.emit("Copied last dictation")
        except Exception as e:
            print(f"[App] copy-last failed: {e}", flush=True)

    # ─── AI cleanup client ───────────────────────────────────────────────

    def _build_ai_client(self) -> Optional["LLMClient"]:
        """Build the LLM client if cleanup is enabled and config is complete.

        For the Ollama provider we ALSO try to start the daemon if it isn't
        already running — that way a user who has Ollama installed but
        forgot to launch it still gets cleanup working transparently. If
        Ollama isn't installed at all, we log a clear message and return
        None; cleanup is skipped (dictation still works).

        Returns None if cleanup is disabled, mis-configured, or unavailable.
        """
        if not self.config.get("ai_cleanup_enabled"):
            return None
        provider = self.config.get("ai_cleanup_provider", "ollama")
        model    = self.config.get("ai_cleanup_model", "")
        api_key  = self.config.get("ai_cleanup_api_key", "")
        base_url = self.config.get("ai_cleanup_base_url", "")
        timeout  = float(self.config.get("ai_cleanup_timeout_sec", 4.0))

        # Ollama needs a running daemon. Try to ensure it's up before we
        # build the client; if it stays down, give up on cleanup but don't
        # crash the app.
        if provider == "ollama":
            ok, msg = ensure_ollama_running(wait_seconds=5.0)
            print(f"[AI cleanup] Ollama check: {msg}", flush=True)
            if not ok:
                print("[AI cleanup] Disabled (Ollama unreachable).", flush=True)
                return None

        try:
            client = LLMClient(
                provider=provider,
                api_key=api_key,
                model=model,
                base_url=base_url,
                timeout=timeout,
            )
        except ValueError as e:
            print(f"[AI cleanup] Bad config: {e}", flush=True)
            return None

        if not client.configured:
            print(f"[AI cleanup] {provider} client not fully configured "
                  f"(missing key / model). Cleanup disabled.", flush=True)
            return None
        print(f"[AI cleanup] Enabled: {provider} / {client.model}", flush=True)
        return client

    # ─── UI Signal Handlers (run on Qt main thread) ──────────────────────

    @staticmethod
    def _play_sound(freq, duration_ms):
        """Play a short beep in a background thread so it doesn't block UI."""
        if winsound is None:
            from personal_whisper.linux_desktop import beep
            beep(freq, duration_ms)
            return
        threading.Thread(target=winsound.Beep, args=(freq, duration_ms), daemon=True).start()

    def _ui_recording_started(self):
        self._play_sound(880, 80)  # short high beep = start
        self.indicator.set_state("recording")
        self.indicator.show()
        self.tray_icon.setIcon(create_circle_icon(COLORS["recording"]))
        self.tray_icon.setToolTip("Personal Whisper — Recording...")

    def _ui_recording_stopped(self):
        self._play_sound(440, 80)  # short low beep = stop
        self.indicator.set_state("processing")
        self.tray_icon.setIcon(create_circle_icon(COLORS["processing"]))
        self.tray_icon.setToolTip("Personal Whisper — Transcribing...")

    def _ui_transcription_ready(self, text: str):
        # Show brief success in the floating indicator only — no popup
        word_count = len(text.split())
        self.indicator.set_state("idle", f"Pasted {word_count} words")
        self.tray_icon.setIcon(create_circle_icon(COLORS["accent"]))
        self.tray_icon.setToolTip("Personal Whisper — Ready")
        # Log to transcription history
        self.history_window.add_entry(text)
        # Reset indicator after 2 seconds
        QTimer.singleShot(2000, lambda: self.indicator.set_state("idle"))

    def _ui_transcription_error(self, error: str):
        self.indicator.set_state("idle", "Error!")
        self.tray_icon.setIcon(create_circle_icon(COLORS["accent"]))
        self.settings_window.update_status(f"Error: {error}", COLORS["recording"])

    def _ui_status_message(self, message: str):
        self.indicator.set_state("idle", message)
        QTimer.singleShot(2000, lambda: self.indicator.set_state("idle"))

    def _ui_model_status(self, message: str):
        color = COLORS["success"] if "ready" in message.lower() else COLORS["processing"]
        self.settings_window.update_status(message, color)
        # Show "Ready!" on the floating pill when model is loaded
        if "ready" in message.lower():
            self._play_sound(660, 60)
            self.indicator.set_state("idle", "Ready! Hold Ctrl+Space")
            QTimer.singleShot(3000, lambda: self.indicator.set_state("idle"))

    # ─── Settings ────────────────────────────────────────────────────────

    def _on_settings_changed(self, new_settings: dict):
        """Handle settings changes from the settings window."""
        old_model = self.config.get("model_size")
        self.config.update(new_settings)
        save_config(self.config)

        # Update formatter
        self.formatter = SmartFormatter(
            remove_fillers=self.config["remove_fillers"],
            apply_voice_commands=self.config["apply_voice_commands"],
            smart_capitalize=self.config["smart_capitalize"],
            format_numbers=self.config["format_numbers"],
        )

        # Rebuild AI cleanup client — config might have toggled the feature
        # or changed provider/model/API key.
        self.ai_client = self._build_ai_client()

        # Update transcriber language
        self.transcriber.language = self.config["language"]

        # Reload model if size changed
        if new_settings.get("model_size") != old_model:
            self.transcriber.change_model(new_settings["model_size"])
            self._load_model_async()

        # Toggle indicator
        if not self.config.get("show_floating_indicator", True):
            self.indicator.hide()

    # ─── Startup ─────────────────────────────────────────────────────────

    def _load_model_async(self):
        """Load the Whisper model in the background."""
        def _load():
            self.signals.model_status.emit(f"Downloading {self.transcriber.model_size} model...")
            try:
                self.transcriber.load_model(
                    progress_callback=lambda msg: self.signals.model_status.emit(msg)
                )
                self.signals.model_status.emit(f"✓ {self.transcriber.model_size} model ready!")
            except Exception as e:
                self.signals.model_status.emit(f"Model error: {e}")

        thread = threading.Thread(target=_load, daemon=True)
        thread.start()

    def run(self):
        """Start the application."""
        # Log the running build up front so the log file always records which
        # version (and last-sync time) this machine is on.
        try:
            from personal_whisper.version import version_line
            print(f"[Personal Whisper] {version_line()}", flush=True)
        except Exception:
            pass

        # Show indicator if enabled
        if self.config.get("show_floating_indicator", True):
            self.indicator.show()

        # Show settings on first run, or if not starting minimized
        if not self.config.get("start_minimized", False):
            self.settings_window.show()

        # macOS: ask for Input Monitoring + Accessibility on first launch
        # (the hotkey and Cmd+V silently do nothing without them).
        if sys.platform == "darwin":
            try:
                from personal_whisper import mac_desktop
                mac_desktop.request_permissions()
                for line in mac_desktop.doctor():
                    print(f"[mac] {line}", flush=True)
            except Exception as e:
                print(f"[mac] permission check failed: {e}", flush=True)

        # Load model in background
        self._load_model_async()

        # Start listening for the global hotkey
        self.hotkey.start()

        # Run the Qt event loop
        exit_code = self.qt_app.exec()

        # Cleanup
        self.hotkey.stop()
        sys.exit(exit_code)

    def _quit(self):
        """Cleanly shut down the application."""
        self.hotkey.stop()
        self.indicator.close()
        self.history_window.close()
        self.settings_window.close()
        self.tray_icon.hide()
        self.qt_app.quit()


def _is_pid_alive(pid: int) -> bool:
    """Return True iff the given PID is currently a live process.

    Used by the single-instance check to distinguish "another copy is
    running, refuse to start" from "lock file is stale because the prior
    instance crashed, take it over." Implemented via Win32 OpenProcess +
    GetExitCodeProcess so we don't rely on third-party deps.
    """
    import ctypes
    if not sys.platform.startswith("win"):
        try:
            os.kill(pid, 0)
            return True
        except PermissionError:
            return True
        except OSError:
            return False
    try:
        kernel32 = ctypes.windll.kernel32
    except (AttributeError, OSError):
        return False  # not Windows; treat as "no live owner"
    PROCESS_QUERY_LIMITED = 0x1000
    STILL_ACTIVE = 259
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED, False, pid)
    if not handle:
        return False
    try:
        exit_code = ctypes.c_ulong(0)
        kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code))
        return exit_code.value == STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def _acquire_single_instance_lock():
    """
    Ensure only one instance of Personal Whisper can run at a time.

    Returns the lock file path on success, or None if another live instance
    already owns it. Uses an atomic O_CREAT|O_EXCL open so two processes
    that race on startup can't both win — exactly one creates the file,
    the other fails. The earlier implementation did `os.path.exists()`
    followed by `open(..., 'w')`, which had a TOCTOU race that let
    duplicate instances slip through when autostart and a manual launch
    fired in the same second.

    On a stale lock (file exists but the recorded PID is dead), we take
    it over.
    """
    import os
    import tempfile

    lock_path = os.path.join(tempfile.gettempdir(), "personal_whisper.lock")
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY

    # Try at most twice: once optimistically, and once after clearing a
    # stale lock. If both attempts fail there's a genuine live owner.
    for _attempt in range(2):
        try:
            fd = os.open(lock_path, flags)
        except FileExistsError:
            # Someone else has the lock — figure out if they're still alive.
            try:
                with open(lock_path, "r") as f:
                    old_pid = int(f.read().strip())
            except (ValueError, OSError):
                old_pid = -1
            if old_pid > 0 and _is_pid_alive(old_pid):
                print("Personal Whisper is already running!", flush=True)
                print("Check your system tray for the icon.", flush=True)
                return None
            # Stale lock — try to remove it and loop once more.
            try:
                os.remove(lock_path)
            except OSError:
                # Couldn't remove — most likely another process is mid-launch.
                # Bail rather than risk a duplicate.
                print("Personal Whisper lock file is busy. Exiting.", flush=True)
                return None
            continue
        else:
            try:
                os.write(fd, str(os.getpid()).encode("utf-8"))
            finally:
                os.close(fd)
            return lock_path

    # Two failed attempts → another instance won the race.
    print("Personal Whisper is already running!", flush=True)
    return None


def _release_lock(lock_path):
    """Remove the lock file on exit."""
    import os
    try:
        if lock_path and os.path.exists(lock_path):
            os.remove(lock_path)
    except Exception:
        pass


def main():
    """Entry point for Personal Whisper."""
    # Single instance check
    lock_path = _acquire_single_instance_lock()
    if lock_path is None:
        # Another instance is running — try to show a quick popup
        try:
            temp_app = QApplication(sys.argv)
            from PyQt6.QtWidgets import QMessageBox
            msg = QMessageBox()
            msg.setWindowTitle("Personal Whisper")
            msg.setText("Personal Whisper is already running!\n\nLook for the icon in your system tray.")
            msg.setIcon(QMessageBox.Icon.Information)
            msg.exec()
        except Exception:
            pass
        return

    try:
        app = PersonalWhisperApp()
        app.run()
    finally:
        _release_lock(lock_path)


if __name__ == "__main__":
    main()
