"""
Privacy-scrubbed troubleshooting report for Personal Whisper.

Purpose: let a user on ANY machine (KG's laptop, Reggie, etc.) capture exactly
what's needed to debug — version, device, config, recent errors — and share it
(clipboard / diagnostics.txt) without anyone having to read raw log files or
remote in. It is ALWAYS user-initiated and NEVER uploads anywhere; the user
chooses where the text goes.

Privacy guarantees (enforced here, not assumed):
  - The actual transcribed WORDS are stripped from log lines (the app logs
    each segment + result; those are redacted to "[redacted]").
  - Secrets in config (api keys, passwords, tokens, credentials) are redacted.
  - The dictation history file's CONTENT is never included — only a count.
Every section is wrapped so one failure can't break the whole report.
"""
from __future__ import annotations

import json
import os
import platform
import re
import socket
import sys
from datetime import datetime
from pathlib import Path


def machine_name() -> str:
    """A filesystem/branch-safe identifier for this machine."""
    raw = socket.gethostname() or "machine"
    return re.sub(r"[^A-Za-z0-9_-]", "_", raw)[:40] or "machine"

_HOME = Path(os.path.expanduser("~"))
_PW_DIR = _HOME / ".personal_whisper"
_APP_LOG = _PW_DIR / "app.log"
_DICTATION_LOG = _PW_DIR / "dictation_log.jsonl"
_CONFIG = _PW_DIR / "config.json"

# Config keys whose values must never leave the machine. Matched as
# substrings, so these must be SPECIFIC enough not to catch innocent keys —
# e.g. plain "key" would wrongly redact "hotkey_key", and "api" would catch
# "smart_cAPItalize". These precise tokens only hit real secrets.
_SECRET_HINTS = ("api_key", "apikey", "password", "passwd",
                 "secret", "token", "credential", "auth")

# Log-line patterns that carry dictated text / private context → redact the
# sensitive portion while keeping the diagnostic shape of the line.
_REDACTORS = [
    (re.compile(r"(Transcription done in [\d.]+s:).*"), r"\1 [redacted]"),
    (re.compile(r"(\s*Segment \[[^\]]*\]:).*"), r"\1 [redacted]"),
    (re.compile(r"(\s*SKIPPED \([^)]*\):).*"), r"\1 [redacted]"),
    # "[AI cleanup] '<raw text>' -> '<cleaned text>' (1.0s)" — both quoted
    # strings are the user's actual words. Keep the marker, drop the text.
    (re.compile(r"(\[AI cleanup\]).*"), r"\1 [redacted]"),
    # Window titles can contain document names etc. Keep app:'exe' (useful),
    # redact the title value.
    (re.compile(r"title:'[^']*'"), "title:[redacted]"),
]


def _redact_log_line(line: str) -> str:
    for pat, repl in _REDACTORS:
        if pat.search(line):
            return pat.sub(repl, line)
    return line


def _section(title: str, body: str) -> str:
    return f"--- {title} ---\n{body.rstrip()}\n"


def _version_block() -> str:
    try:
        from personal_whisper.version import get_version_info
        v = get_version_info()
        return (f"build:       {v.get('commit')}\n"
                f"built:       {v.get('commit_date')}\n"
                f"last synced: {v.get('last_sync') or '(never / not git)'}\n"
                f"latest msg:  {v.get('subject')}")
    except Exception as e:
        return f"(version unavailable: {e})"


def _platform_block() -> str:
    try:
        return (f"os:        {platform.platform()}\n"
                f"python:    {sys.version.split()[0]} "
                f"({'64' if sys.maxsize > 2**32 else '32'}-bit)\n"
                f"machine:   {platform.machine()}")
    except Exception as e:
        return f"(platform unavailable: {e})"


def _gpu_block() -> str:
    lines = []
    try:
        import ctranslate2
        n = ctranslate2.get_cuda_device_count()
        lines.append(f"cuda devices seen: {n}")
        if n > 0:
            try:
                types = ctranslate2.get_supported_compute_types("cuda")
                lines.append(f"cuda compute types: {sorted(types)}")
            except Exception:
                pass
    except Exception as e:
        lines.append(f"ctranslate2 probe failed: {e}")
    # Are the CUDA runtime DLLs actually installed?
    try:
        from personal_whisper import ensure_gpu_libs
        lines.append(f"cuda libs installed: {ensure_gpu_libs.cuda_libs_present()}")
    except Exception:
        pass
    return "\n".join(lines) or "(no GPU info)"


def _config_block() -> str:
    try:
        data = json.loads(_CONFIG.read_text(encoding="utf-8")) if _CONFIG.exists() else {}
    except Exception as e:
        return f"(config unreadable: {e})"
    if not data:
        return "(no config saved yet)"
    out = []
    for k in sorted(data):
        v = data[k]
        if any(h in k.lower() for h in _SECRET_HINTS):
            v = "***REDACTED***" if v else "(empty)"
        out.append(f"{k}: {v}")
    return "\n".join(out)


def _dictation_stats_block() -> str:
    try:
        if not _DICTATION_LOG.exists():
            return "dictation log: (none yet)"
        n = sum(1 for ln in _DICTATION_LOG.open(encoding="utf-8") if ln.strip())
        size_kb = _DICTATION_LOG.stat().st_size / 1024
        return f"dictation log: {n} entries, {size_kb:.0f} KB (content NOT included)"
    except Exception as e:
        return f"(dictation stats unavailable: {e})"


def _log_tail_block(max_lines: int = 60) -> str:
    try:
        if not _APP_LOG.exists():
            return "(no app.log found)"
        lines = _APP_LOG.read_text(encoding="utf-8", errors="replace").splitlines()
        tail = lines[-max_lines:]
        scrubbed = [_redact_log_line(ln) for ln in tail]
        return "\n".join(scrubbed)
    except Exception as e:
        return f"(log unavailable: {e})"


def build_diagnostics() -> str:
    """Assemble the full scrubbed troubleshooting report as a string."""
    try:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    except Exception:
        stamp = "(unknown time)"
    parts = [
        "===== Personal Whisper diagnostics =====",
        "(transcription text + secrets are redacted)",
        f"machine:   {machine_name()}",
        f"generated: {stamp}",
        "",
        _section("Version", _version_block()),
        _section("Platform", _platform_block()),
        _section("GPU / acceleration", _gpu_block()),
        _section("Settings (secrets redacted)", _config_block()),
        _section("Usage", _dictation_stats_block()),
        _section("Recent log (dictation text redacted)", _log_tail_block()),
    ]
    return "\n".join(parts)


def write_diagnostics_file() -> str:
    """Write the report to ~/.personal_whisper/diagnostics.txt; return the path."""
    report = build_diagnostics()
    path = _PW_DIR / "diagnostics.txt"
    try:
        _PW_DIR.mkdir(parents=True, exist_ok=True)
        path.write_text(report, encoding="utf-8")
    except Exception:
        pass
    return str(path)
