"""
Per-dictation audit log for Personal Whisper.

Every time you release Ctrl+Space, one line of JSON is appended to:
  %USERPROFILE%/.personal_whisper/dictation_log.jsonl

Each entry captures the raw Whisper output, the formatted text, audio
duration, and any flags the formatter raised (e.g. 'first_word_stripped').
The file rolls over automatically once it gets large.

Why JSONL: easy to grep/cat/feed to Claude when something looks wrong.
You can paste the most recent entries into a chat with the message
"this transcription was wrong" and the AI sees exactly what Whisper
produced + how the formatter mangled (or didn't mangle) it.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime
from typing import Any, Optional

_LOCK = threading.Lock()
_LOG_DIR = os.path.join(os.path.expanduser("~"), ".personal_whisper")
_LOG_PATH = os.path.join(_LOG_DIR, "dictation_log.jsonl")
_MAX_BYTES = 2 * 1024 * 1024   # roll over when the file passes 2 MB
_KEEP_TAIL_LINES = 500          # after rollover, keep the most recent N entries


def _ensure_log_dir() -> None:
    try:
        os.makedirs(_LOG_DIR, exist_ok=True)
    except OSError:
        pass


def _maybe_rollover() -> None:
    """When the log gets large, keep just the last _KEEP_TAIL_LINES entries.

    Cheaper than rotating to dated files for a tool that's only used by one
    person — there's no value in archiving a year of dictation history.
    """
    try:
        if os.path.getsize(_LOG_PATH) < _MAX_BYTES:
            return
    except OSError:
        return

    try:
        with open(_LOG_PATH, "r", encoding="utf-8") as f:
            lines = f.readlines()
    except OSError:
        return

    tail = lines[-_KEEP_TAIL_LINES:]
    try:
        with open(_LOG_PATH, "w", encoding="utf-8") as f:
            f.writelines(tail)
    except OSError:
        pass


def log_dictation(
    raw_text: str,
    formatted_text: str,
    audio_duration_sec: Optional[float] = None,
    flags: Optional[dict[str, Any]] = None,
) -> None:
    """Append one dictation entry to the audit log.

    Best-effort — never raises so a logging failure can't break the
    user's dictation flow.
    """
    try:
        _ensure_log_dir()
        with _LOCK:
            _maybe_rollover()
            entry = {
                "ts":         datetime.now().isoformat(timespec="seconds"),
                "audio_sec":  round(audio_duration_sec, 2) if audio_duration_sec else None,
                "raw":        raw_text,
                "formatted":  formatted_text,
                "flags":      flags or {},
            }
            with open(_LOG_PATH, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        # Never let logging break dictation
        pass


def log_path() -> str:
    """Return the full path to the dictation log file (for the UI to expose)."""
    return _LOG_PATH


def tail(n: int = 20) -> list[dict[str, Any]]:
    """Return the last N entries as parsed dicts. Useful for debug tooling."""
    try:
        with open(_LOG_PATH, "r", encoding="utf-8") as f:
            lines = f.readlines()[-n:]
        out = []
        for line in lines:
            line = line.strip()
            if line:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    pass
        return out
    except OSError:
        return []
