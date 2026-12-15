#!/usr/bin/env python3
"""
Personal Whisper MCP server (local, stdlib-only).

Exposes the user's dictation history to MCP-aware clients (Claude Code,
Claude Desktop, Cursor) so they can answer questions like:
  - "what did I dictate this morning?"
  - "summarize my dictations from yesterday by app"
  - "find any dictations where I mentioned Reggie"

All data stays on the user's machine — the server reads the local
dictation_log.jsonl directly with no network calls.

Protocol: JSON-RPC 2.0 over stdio (the standard MCP transport). The
methods are the small public surface every MCP host expects:
  - initialize
  - tools/list
  - tools/call

PEP 723 inline metadata declares no third-party dependencies — runs
on any Python 3.10+ that's already on the user's PATH, no `pip install`
needed. Mirrors Wispr Flow's bundling approach (stdlib + uv-run).

Usage from Claude Desktop / Claude Code: add this to your MCP config:
  {
    "mcpServers": {
      "personal-whisper": {
        "command": "python3",
        "args": ["C:/.../Personal Whisper/personal_whisper/mcp_server.py"]
      }
    }
  }
"""

# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timedelta
from pathlib import Path

SERVER_NAME = "personal-whisper"
SERVER_VERSION = "0.1.0"
PROTOCOL_VERSION = "2024-11-05"

# Resolve the dictation log. We honor an explicit override first (useful
# for testing), then the OS default.
def _default_log_path() -> Path:
    env = os.environ.get("PERSONAL_WHISPER_LOG_PATH")
    if env:
        return Path(env)
    return Path.home() / ".personal_whisper" / "dictation_log.jsonl"


LOG_PATH = _default_log_path()


# ─── Data access ───────────────────────────────────────────────────

def _iter_entries() -> "list[dict]":
    """Read the dictation log and return all non-empty entries.

    Empty (Whisper detected nothing) entries are filtered. Malformed
    lines are silently skipped — log corruption shouldn't break the
    MCP server.
    """
    if not LOG_PATH.exists():
        return []
    out: list[dict] = []
    try:
        with LOG_PATH.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not (d.get("raw") or d.get("formatted")):
                    continue
                out.append(d)
    except OSError:
        return []
    return out


def _format_entry(d: dict, *, with_raw: bool = False) -> dict:
    """Project a log entry into a stable shape for MCP responses."""
    ts = d.get("ts", "")
    out = {
        "id": ts,                          # the timestamp acts as a unique key
        "timestamp": ts,
        "audio_sec": d.get("audio_sec"),
        "text": (d.get("formatted") or d.get("raw") or "").strip(),
    }
    if with_raw and d.get("raw"):
        out["raw_text"] = d.get("raw").strip()
    # Some richer fields land on entries that went through the AI cleanup
    # path with app-context (commits 52bb784, 6096933 onward). Surface
    # what's there — agents can correlate by app.
    flags = d.get("flags") or {}
    ai = flags.get("ai_cleanup") or {}
    if ai:
        out["ai_cleanup"] = {
            "applied": ai.get("reason") == "applied",
            "took_sec": ai.get("took_sec"),
            "app_context": ai.get("app_context"),
        }
    return out


# ─── Tool implementations ──────────────────────────────────────────

def _parse_date(spec: str | None) -> datetime | None:
    if not spec:
        return None
    # YYYY-MM-DD or full ISO
    try:
        return datetime.fromisoformat(spec)
    except ValueError:
        return None


def tool_search_dictations(args: dict) -> dict:
    """List/search the user's dictations.

    Args:
      query:       optional case-insensitive substring filter on the text
      since:       optional ISO date (e.g. "2026-05-14") — only entries on/after
      until:       optional ISO date — only entries on/before
      app:         optional substring filter on the captured app context
      limit:       max number of results (default 25, max 200)
      include_raw: if true, include the raw Whisper output too
    """
    query = (args.get("query") or "").strip().lower()
    since = _parse_date(args.get("since"))
    until = _parse_date(args.get("until"))
    if until is not None:
        # Treat "until 2026-05-14" as inclusive — accept anything during that day.
        until = until + timedelta(days=1)
    app_filter = (args.get("app") or "").strip().lower()
    limit = max(1, min(200, int(args.get("limit") or 25)))
    include_raw = bool(args.get("include_raw"))

    matches: list[dict] = []
    for d in _iter_entries():
        text = (d.get("formatted") or d.get("raw") or "").strip()
        if query and query not in text.lower():
            continue
        try:
            ts = datetime.fromisoformat(d.get("ts", "")[:19])
        except (ValueError, TypeError):
            ts = None
        if since and ts and ts < since:
            continue
        if until and ts and ts > until:
            continue
        if app_filter:
            ai = (d.get("flags") or {}).get("ai_cleanup") or {}
            ctx = (ai.get("app_context") or "").lower()
            if app_filter not in ctx:
                continue
        matches.append(_format_entry(d, with_raw=include_raw))

    # Most recent first
    matches.sort(key=lambda e: e.get("timestamp", ""), reverse=True)
    return {
        "results": matches[:limit],
        "total_matched": len(matches),
        "returned": min(len(matches), limit),
    }


def tool_get_dictation(args: dict) -> dict:
    """Return the full record for a specific dictation by its timestamp id."""
    target = (args.get("id") or "").strip()
    if not target:
        return {"error": "id is required"}
    for d in _iter_entries():
        if d.get("ts", "")[: len(target)] == target:
            return _format_entry(d, with_raw=True)
    return {"error": f"no dictation found with id {target!r}"}


def tool_recent_dictations(args: dict) -> dict:
    """Return the most-recent N dictations. Shortcut for the common case."""
    limit = max(1, min(50, int(args.get("limit") or 10)))
    entries = _iter_entries()
    entries.sort(key=lambda d: d.get("ts", ""), reverse=True)
    return {
        "results": [_format_entry(d, with_raw=bool(args.get("include_raw")))
                    for d in entries[:limit]],
        "returned": min(len(entries), limit),
    }


def tool_dictation_stats(args: dict) -> dict:
    """Aggregate stats — useful for an agent answering "how much did I dictate
    this week?" or "what apps do I dictate into most?". Returns counts,
    totals, and a top-apps breakdown over the requested window.
    """
    since = _parse_date(args.get("since"))
    until = _parse_date(args.get("until"))
    if until is not None:
        until = until + timedelta(days=1)

    count = 0
    total_audio = 0.0
    total_words = 0
    app_counts: dict[str, int] = {}
    for d in _iter_entries():
        try:
            ts = datetime.fromisoformat(d.get("ts", "")[:19])
        except (ValueError, TypeError):
            ts = None
        if since and ts and ts < since:
            continue
        if until and ts and ts > until:
            continue
        count += 1
        total_audio += float(d.get("audio_sec") or 0)
        text = (d.get("formatted") or d.get("raw") or "").strip()
        total_words += len(text.split())
        ai = (d.get("flags") or {}).get("ai_cleanup") or {}
        ctx = ai.get("app_context") or ""
        # Pull the app name out of the context string — e.g.
        # "App: slack.exe. Slack message..." -> "slack.exe"
        # "Browser (chrome.exe) on gmail." -> "gmail"
        m = re.match(r"App:\s*([\S]+)\.", ctx)
        if m:
            app = m.group(1)
        else:
            m = re.match(r"Browser\s*\([^)]+\)\s*on\s+([\S]+)\.?", ctx, re.I)
            app = m.group(1) if m else "unknown"
        app_counts[app] = app_counts.get(app, 0) + 1

    top_apps = sorted(app_counts.items(), key=lambda x: -x[1])[:8]
    return {
        "count": count,
        "total_audio_sec": round(total_audio, 1),
        "total_words": total_words,
        "avg_audio_sec": round(total_audio / count, 1) if count else 0,
        "avg_words": round(total_words / count, 1) if count else 0,
        "top_apps": [{"app": a, "count": c} for a, c in top_apps],
        "window": {
            "since": args.get("since"),
            "until": args.get("until"),
        },
    }


TOOLS = {
    "search_dictations": {
        "description": (
            "Search or list the user's dictation history. Filter by text "
            "(substring), date range, or app context. Returns most-recent "
            "results first."
        ),
        "schema": {
            "type": "object",
            "properties": {
                "query":       {"type": "string", "description": "case-insensitive substring filter on the dictation text"},
                "since":       {"type": "string", "description": "ISO date — only entries on/after"},
                "until":       {"type": "string", "description": "ISO date — only entries on/before"},
                "app":         {"type": "string", "description": "substring filter on app context (e.g. 'slack', 'outlook', 'gmail')"},
                "limit":       {"type": "integer", "description": "max results (default 25, max 200)"},
                "include_raw": {"type": "boolean", "description": "include raw Whisper output alongside cleaned text"},
            },
        },
        "fn": tool_search_dictations,
    },
    "get_dictation": {
        "description": "Read the full record for a specific dictation by its timestamp id.",
        "schema": {
            "type": "object",
            "properties": {
                "id": {"type": "string", "description": "the timestamp id returned by search_dictations"},
            },
            "required": ["id"],
        },
        "fn": tool_get_dictation,
    },
    "recent_dictations": {
        "description": "Return the most-recent N dictations. Default 10, max 50.",
        "schema": {
            "type": "object",
            "properties": {
                "limit":       {"type": "integer", "description": "how many to return (default 10, max 50)"},
                "include_raw": {"type": "boolean"},
            },
        },
        "fn": tool_recent_dictations,
    },
    "dictation_stats": {
        "description": (
            "Aggregate stats over the user's dictation history — total count, "
            "total audio seconds, words spoken, and a breakdown of which apps "
            "they dictated into most. Useful for 'how productive was I this "
            "week' questions."
        ),
        "schema": {
            "type": "object",
            "properties": {
                "since": {"type": "string", "description": "ISO date — only entries on/after"},
                "until": {"type": "string", "description": "ISO date — only entries on/before"},
            },
        },
        "fn": tool_dictation_stats,
    },
}


# ─── JSON-RPC plumbing ────────────────────────────────────────────

def _ok(req_id, result):
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _err(req_id, code, message):
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def _handle(req: dict) -> dict | None:
    """Dispatch a single JSON-RPC request and return the response (or None
    for notifications which expect no response)."""
    method = req.get("method")
    req_id = req.get("id")
    params = req.get("params") or {}

    if method == "initialize":
        return _ok(req_id, {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {"tools": {}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        })

    if method == "notifications/initialized":
        # Notifications get no response.
        return None

    if method == "tools/list":
        return _ok(req_id, {
            "tools": [
                {"name": name, "description": t["description"], "inputSchema": t["schema"]}
                for name, t in TOOLS.items()
            ]
        })

    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        tool = TOOLS.get(name)
        if tool is None:
            return _err(req_id, -32601, f"unknown tool: {name}")
        try:
            result = tool["fn"](args)
        except Exception as e:
            return _err(req_id, -32603, f"{type(e).__name__}: {e}")
        return _ok(req_id, {
            "content": [{"type": "text", "text": json.dumps(result, indent=2, default=str)}]
        })

    if method == "shutdown":
        return _ok(req_id, {})

    if req_id is None:
        # Unknown notification — silently ignore.
        return None
    return _err(req_id, -32601, f"unknown method: {method}")


def main() -> None:
    """Read JSON-RPC requests from stdin, write responses to stdout.

    MCP uses line-delimited JSON; one request per line, one response per line.
    """
    # CLI: --db-path overrides log location (matches Wispr Flow's convention)
    # for testing or non-default installs.
    global LOG_PATH
    args = sys.argv[1:]
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--log-path" and i + 1 < len(args):
            LOG_PATH = Path(args[i + 1]).expanduser()
            i += 2
            continue
        if a in ("-h", "--help"):
            sys.stderr.write(__doc__ + "\n")
            sys.exit(0)
        i += 1

    # Print a banner to stderr so clients see we're alive (stdout is reserved
    # for JSON-RPC).
    sys.stderr.write(
        f"[{SERVER_NAME} v{SERVER_VERSION}] reading log at {LOG_PATH}\n"
    )
    sys.stderr.flush()

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as e:
            err = _err(None, -32700, f"parse error: {e}")
            sys.stdout.write(json.dumps(err) + "\n")
            sys.stdout.flush()
            continue
        resp = _handle(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, default=str) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
