"""
Version / update reporting for Personal Whisper.

The app auto-updates by pulling this git repo on launch, so the most truthful
"version" is the checked-out git commit — no manual version bumping needed.
This module reads that at runtime and also reports when THIS machine last
synced from GitHub, so a user (or KG, comparing his desktop vs laptop) can
tell at a glance exactly what build is running and whether updates are
landing.

All git calls are dependency-free subprocess calls, never prompt for
credentials (GIT_TERMINAL_PROMPT=0), never pop a console window on Windows
(CREATE_NO_WINDOW), and degrade gracefully to "unknown" when this isn't a
git checkout (e.g. a plain ZIP install).
"""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parent.parent
# Avoid flashing a console window when running under pythonw.exe (no console).
_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


def _run_git(args, timeout: float = 5.0):
    """Run a git command in the project dir. Returns (returncode, stdout, stderr).
    Never raises; never prompts for credentials; never opens a console."""
    try:
        r = subprocess.run(
            ["git", *args],
            cwd=str(_PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=timeout,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"},
            creationflags=_NO_WINDOW,
        )
        return r.returncode, r.stdout.strip(), r.stderr.strip()
    except Exception as e:
        return 1, "", str(e)


def _git(*args) -> str:
    """Run a read-only git query; return stdout or '' on failure."""
    code, out, _ = _run_git(list(args))
    return out if code == 0 else ""


def get_version_info() -> dict:
    """Gather the running build's identity. All fields are best-effort."""
    commit = _git("rev-parse", "--short", "HEAD")
    info = {
        "is_git": bool(commit),
        "commit": commit or "unknown",
        "subject": _git("log", "-1", "--format=%s"),
        "commit_date": _git("log", "-1", "--format=%cd",
                            "--date=format:%Y-%m-%d %H:%M"),
        "last_sync": "",
    }
    # When did THIS machine last fetch from origin? FETCH_HEAD is rewritten on
    # every successful fetch/pull, so its mtime is the last-synced timestamp.
    try:
        fetch_head = _PROJECT_ROOT / ".git" / "FETCH_HEAD"
        if fetch_head.exists():
            ts = fetch_head.stat().st_mtime
            info["last_sync"] = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    except Exception:
        pass
    return info


def version_line() -> str:
    """One-line human-readable build string for the Settings footer / logs."""
    v = get_version_info()
    if not v["is_git"]:
        return "Version: manual install (not auto-updating)"
    parts = [f"Version {v['commit']}"]
    if v["commit_date"]:
        parts.append(f"built {v['commit_date']}")
    if v["last_sync"]:
        parts.append(f"last synced {v['last_sync']}")
    return "  |  ".join(parts)


def check_for_updates(timeout: float = 20.0) -> dict:
    """Fetch from origin and report whether this machine is behind.

    Returns a dict with 'status' one of:
      - 'current'  : up to date (with 'commit')
      - 'behind'   : updates available (with 'behind' count) — applied on next launch
      - 'no_git'   : not a git checkout (manual install)
      - 'error'    : couldn't reach GitHub (with 'detail'; e.g. no saved
                     credentials on this machine — exactly the laptop case)
    """
    if not _git("rev-parse", "--short", "HEAD"):
        return {"status": "no_git"}

    # Which branch are we tracking? Default to main.
    branch = _git("rev-parse", "--abbrev-ref", "HEAD") or "main"
    code, _out, err = _run_git(["fetch", "origin", branch], timeout=timeout)
    if code != 0:
        return {"status": "error",
                "detail": err.splitlines()[-1] if err else "could not reach GitHub"}

    local = _git("rev-parse", "HEAD")
    remote = _git("rev-parse", f"origin/{branch}")
    if not remote:
        return {"status": "error", "detail": f"no origin/{branch}"}
    if local == remote:
        return {"status": "current", "commit": local[:7]}
    behind = _git("rev-list", "--count", f"HEAD..origin/{branch}")
    return {"status": "behind", "behind": behind or "?", "branch": branch}
