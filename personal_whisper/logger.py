"""
Simple file logger for Personal Whisper.
Redirects stdout/stderr to a log file when running without a console.
"""

import sys
import os
import datetime


LOG_DIR = os.path.join(os.path.expanduser("~"), ".personal_whisper")
LOG_FILE = os.path.join(LOG_DIR, "app.log")


class FileLogger:
    """Writes to both a log file and the original stream (if available)."""

    def __init__(self, log_path, original_stream=None):
        os.makedirs(os.path.dirname(log_path), exist_ok=True)
        self._file = open(log_path, "w", encoding="utf-8")
        self._original = original_stream

    def write(self, text):
        if text:
            self._file.write(text)
            self._file.flush()
            if self._original:
                try:
                    self._original.write(text)
                    self._original.flush()
                except Exception:
                    pass

    def flush(self):
        self._file.flush()
        if self._original:
            try:
                self._original.flush()
            except Exception:
                pass


def setup_logging():
    """Redirect stdout and stderr to the log file."""
    logger = FileLogger(LOG_FILE, original_stream=sys.stdout)
    err_logger = FileLogger(LOG_FILE, original_stream=sys.stderr)
    sys.stdout = logger
    sys.stderr = err_logger
    print(f"Personal Whisper log - {datetime.datetime.now()}")
    print(f"Log file: {LOG_FILE}")
    print()
