"""
Personal Whisper Coach — analyse the dictation audit log and propose / apply fixes.

Reads ~/.personal_whisper/dictation_log.jsonl (written by app.py on every
Ctrl+Space release) and produces a markdown report with concrete suggestions.

Two modes:

  python coach.py
      Read-only review. Writes coach_report.md, no edits applied.

  python coach.py --auto-apply
      Same as above, plus: any word seen as the start-of-dictation
      hallucination AUTO_APPLY_THRESHOLD or more times gets automatically
      added to personal_whisper/custom_words.json with an empty value
      (the 'strip this hallucination' marker). Every auto-action is
      written to ~/.personal_whisper/coach_actions.log so you can audit
      and undo if needed.

      The launcher invokes this mode on each launch (see Start Personal
      Whisper.bat). To prevent running multiple times a day, we record
      the last successful run in ~/.personal_whisper/coach_last_run and
      bail early if today's run already happened.

The Claude Code deep-review path (COACH.md) is independent of this script.
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

LOG_PATH = Path.home() / ".personal_whisper" / "dictation_log.jsonl"
REPORT_PATH = Path(__file__).parent / "coach_report.md"
CUSTOM_WORDS_PATH = Path(__file__).parent / "personal_whisper" / "custom_words.json"
ACTIONS_LOG_PATH = Path.home() / ".personal_whisper" / "coach_actions.log"
LAST_RUN_PATH = Path.home() / ".personal_whisper" / "coach_last_run"
DEFAULT_WORDS_PATH = Path(__file__).parent / "personal_whisper" / "default_words.json"

# Matches a "word" token for the raw<->formatted substitution diff.
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'.\-]*")
# A recurring whole-word mishear must repeat this many times before we suggest it.
SUBSTITUTION_THRESHOLD = 3

# How many recent days to consider for the analysis
LOOKBACK_DAYS = 14
# A first-word substitution must repeat this many times before we propose a fix
FIRST_WORD_REPEAT_THRESHOLD = 2
# Audio with this many seconds per word is suspicious (very long for a short result)
SUSPICIOUS_SEC_PER_WORD = 1.5
# In --auto-apply mode, only auto-add when we have this many repeated hits.
# Higher than the suggest threshold so the human gets to see borderline cases
# in the report before they're permanently applied.
AUTO_APPLY_THRESHOLD = 3


def load_entries(since: datetime | None = None) -> list[dict]:
    if not LOG_PATH.exists():
        print(f"No audit log found at {LOG_PATH}.")
        print("Use Personal Whisper for a few dictations, then re-run this.")
        return []
    entries: list[dict] = []
    with LOG_PATH.open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            try:
                e = json.loads(line)
            except json.JSONDecodeError:
                continue
            if since:
                ts = e.get("ts", "")
                try:
                    when = datetime.fromisoformat(ts)
                    if when < since:
                        continue
                except ValueError:
                    pass
            entries.append(e)
    return entries


def load_custom_words() -> dict:
    if not CUSTOM_WORDS_PATH.exists():
        return {}
    try:
        with CUSTOM_WORDS_PATH.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return {k: v for k, v in data.items() if not k.startswith("_")}
    except (json.JSONDecodeError, OSError):
        return {}


def _known_word_keys() -> set[str]:
    """Lowercased keys already covered by custom_words.json + default_words.json
    (so we don't re-suggest things the dictionary already handles)."""
    keys: set[str] = set()
    for p in (CUSTOM_WORDS_PATH, DEFAULT_WORDS_PATH):
        try:
            with p.open("r", encoding="utf-8") as f:
                data = json.load(f)
            keys.update(k.lower() for k in data if not k.startswith("_"))
        except (json.JSONDecodeError, OSError):
            continue
    return keys


def _word_tokens(s: str) -> list[str]:
    return _WORD_RE.findall(s or "")


def find_recurring_word_substitutions(entries: list[dict]) -> list[tuple[str, str, int, list[str]]]:
    """Find single-word corrections that recurred across dictations — a word
    Whisper heard (raw) that the final text (formatted, after dictionary + AI
    cleanup) consistently replaced with a different word. Promoting these to
    custom_words.json makes the fix instant + deterministic (no AI dependence).

    Conservative: only 1:1 token substitutions; lowercased diff so pure case
    changes are ignored; skips words already in the dictionary; skips tokens
    < 3 chars; requires SUBSTITUTION_THRESHOLD repeats. Returns
    (heard, corrected, count, samples). Suggestion only — never auto-applied.
    """
    known = _known_word_keys()
    pair_counter: Counter[tuple[str, str]] = Counter()
    samples: dict[tuple[str, str], list[str]] = defaultdict(list)
    for e in entries:
        # Strip surrounding punctuation so "to." doesn't read as a substitution
        # for "to"; internal . and - are kept (e-mail, config.json).
        rtok = [t for t in (x.strip(".,'!?;:-") for x in _word_tokens(e.get("raw") or "")) if t]
        ftok = [t for t in (x.strip(".,'!?;:-") for x in _word_tokens(e.get("formatted") or "")) if t]
        if not rtok or not ftok:
            continue
        rlow = [t.lower() for t in rtok]
        flow = [t.lower() for t in ftok]
        sm = difflib.SequenceMatcher(a=rlow, b=flow, autojunk=False)
        for tag, i1, i2, j1, j2 in sm.get_opcodes():
            if tag != "replace" or (i2 - i1) != 1 or (j2 - j1) != 1:
                continue
            heard = rlow[i1]
            correct = ftok[j1]                # stripped, original case
            if heard == correct.lower():      # pure case change — not a mishear
                continue
            if heard.endswith(correct.lower()):
                continue                       # glued leading-hallucination
                                               # (picasThe -> The) — the strip
                                               # handles those, not the dictionary
            if len(heard) < 3 or heard in known:
                continue
            pair_counter[(heard, correct)] += 1
            if len(samples[(heard, correct)]) < 2:
                samples[(heard, correct)].append((e.get("raw") or "")[:60])
    return [
        (h, c, n, samples[(h, c)])
        for (h, c), n in pair_counter.most_common()
        if n >= SUBSTITUTION_THRESHOLD
    ]


def find_recurring_first_word_changes(entries: list[dict]) -> list[tuple[str, int, list[str]]]:
    """Return (heard_word, count, sample_dictations) sorted by count desc.

    Surfaces words that the formatter changed away from at the start of a
    dictation more than once — strong candidate for adding to custom_words.json.
    """
    heard_counter: Counter[str] = Counter()
    samples: dict[str, list[str]] = defaultdict(list)
    for e in entries:
        flags = e.get("flags") or {}
        ch = flags.get("first_word_changed") or {}
        if ch:
            heard = (ch.get("from") or "").strip()
            if heard:
                heard_counter[heard.lower()] += 1
                if len(samples[heard.lower()]) < 3:
                    samples[heard.lower()].append(e.get("raw") or "")
    return [
        (heard, n, samples[heard])
        for heard, n in heard_counter.most_common()
        if n >= FIRST_WORD_REPEAT_THRESHOLD
    ]


def find_suspicious_short_transcriptions(entries: list[dict]) -> list[dict]:
    """Long audio that produced very few words — possibly mic dropout or model issue."""
    out = []
    for e in entries:
        audio_sec = e.get("audio_sec") or 0
        formatted = e.get("formatted") or ""
        word_count = len(formatted.split())
        if audio_sec >= 4 and word_count and (audio_sec / word_count) >= SUSPICIOUS_SEC_PER_WORD:
            out.append(e)
        elif audio_sec >= 4 and word_count == 0:
            out.append(e)
    return out


def find_empty_transcriptions(entries: list[dict]) -> int:
    return sum(1 for e in entries if (e.get("flags") or {}).get("empty_transcription"))


def find_formatter_drops(entries: list[dict]) -> list[dict]:
    return [e for e in entries if (e.get("flags") or {}).get("formatter_dropped_everything")]


def render_report(entries: list[dict]) -> str:
    if not entries:
        return "# Personal Whisper Coach\n\nNo recent dictations to analyse.\n"

    custom = load_custom_words()
    already_marked = {k.lower() for k in custom}

    out: list[str] = []
    out.append(f"# Personal Whisper Coach Report")
    out.append(f"Generated: {datetime.now().isoformat(timespec='seconds')}")
    out.append(f"Window:    last {LOOKBACK_DAYS} days, {len(entries)} dictation(s)")
    out.append("")

    # Section: recurring first-word substitutions
    repeats = find_recurring_first_word_changes(entries)
    out.append("## 1. Words to add to `custom_words.json`")
    if not repeats:
        out.append("_No recurring first-word substitutions to act on._")
    else:
        out.append("These words were stripped from the start of multiple dictations.")
        out.append("Adding them to `custom_words.json` with empty value (e.g. `\"X\": \"\"`)")
        out.append("makes the strip explicit and persistent.")
        out.append("")
        out.append("| Heard | Times | Already in custom_words.json? | Sample raw transcription |")
        out.append("|---|---|---|---|")
        for heard, count, samples in repeats:
            already = "yes" if heard in already_marked else "**no — add it**"
            sample = (samples[0] if samples else "").replace("|", "\\|")[:60]
            out.append(f"| `{heard}` | {count} | {already} | {sample} |")
    out.append("")

    # Section: long audio, short text
    suspicious = find_suspicious_short_transcriptions(entries)
    out.append("## 2. Suspicious dictations (long audio, short / no text)")
    if not suspicious:
        out.append("_None — all dictations had a sensible word-rate._")
    else:
        out.append("These dictations had long audio but very few words. Common causes:")
        out.append("microphone problem, background noise overpowering speech, or model")
        out.append("rejecting most of it as silence/non-speech. Worth listening to a few.")
        out.append("")
        out.append("| When | Audio (s) | Word count | Formatted text |")
        out.append("|---|---|---|---|")
        for e in suspicious[:10]:
            ts = e.get("ts", "?")
            sec = e.get("audio_sec", "?")
            wc = len((e.get("formatted") or "").split())
            txt = (e.get("formatted") or "").replace("|", "\\|")[:60]
            out.append(f"| {ts} | {sec} | {wc} | {txt} |")
    out.append("")

    # Section: empty / dropped
    empty = find_empty_transcriptions(entries)
    drops = find_formatter_drops(entries)
    out.append("## 3. Empty transcriptions and formatter drops")
    out.append(f"Empty transcriptions (Whisper returned nothing): **{empty}**")
    out.append(f"Formatter dropped everything (raw text was non-empty but formatted was blank): **{len(drops)}**")
    if drops:
        out.append("")
        out.append("Sample drops (raw text the formatter wiped):")
        out.append("")
        for e in drops[:5]:
            raw = (e.get("raw") or "").strip()
            out.append(f"- `{raw[:120]}`")
    out.append("")

    # Section: recurring whole-word mishears worth promoting to the dictionary
    subs = find_recurring_word_substitutions(entries)
    out.append("## 4. Recurring word corrections to consider (mishears)")
    if not subs:
        out.append("_No recurring word-level corrections detected._")
    else:
        out.append("These single-word corrections recurred (Whisper heard the left;")
        out.append("the final text used the right). Adding them to `custom_words.json`")
        out.append("makes the fix instant + deterministic — no reliance on the AI pass.")
        out.append("Review first; recurrence is a heuristic, not proof.")
        out.append("")
        out.append("| Heard | Corrected to | Times | Suggested entry |")
        out.append("|---|---|---|---|")
        for heard, correct, count, _s in subs[:20]:
            out.append(f"| `{heard}` | `{correct}` | {count} | `\"{heard}\": \"{correct}\"` |")
    out.append("")

    # Section: how to apply
    out.append("## How to apply these fixes")
    out.append("")
    out.append("1. Open `personal_whisper/custom_words.json`.")
    out.append("2. For each word in section 1, add a line like `\"<heard>\": \"\"` (drop)")
    out.append("   or `\"<heard>\": \"<correct>\"` (replace).")
    out.append("3. Save. The next dictation picks up the changes — no restart needed")
    out.append("   (the formatter reloads `custom_words.json` on every dictation).")
    out.append("")
    out.append("For deeper fixes (formatter regex changes, speech_profile updates),")
    out.append("see `COACH.md` for the Claude Code review workflow.")

    return "\n".join(out) + "\n"


def already_ran_today() -> bool:
    """Return True if coach.py --auto-apply already ran today.

    Lets us safely call this script on every launcher invocation without
    re-applying the same fixes a dozen times in one day.
    """
    try:
        if not LAST_RUN_PATH.exists():
            return False
        last = LAST_RUN_PATH.read_text(encoding="utf-8").strip()
        return last == date.today().isoformat()
    except OSError:
        return False


def mark_ran_today() -> None:
    try:
        LAST_RUN_PATH.parent.mkdir(parents=True, exist_ok=True)
        LAST_RUN_PATH.write_text(date.today().isoformat(), encoding="utf-8")
    except OSError:
        pass


def append_action_log(message: str) -> None:
    """Append a line to coach_actions.log so the user can see what auto-applied."""
    try:
        ACTIONS_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with ACTIONS_LOG_PATH.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now().isoformat(timespec='seconds')}  {message}\n")
    except OSError:
        pass


def auto_apply_high_confidence_fixes(entries: list[dict]) -> list[str]:
    """Auto-add high-confidence first-word hallucinations to custom_words.json.

    Returns a list of human-readable descriptions of the actions taken.
    """
    if not CUSTOM_WORDS_PATH.exists():
        return []

    repeats = find_recurring_first_word_changes(entries)
    if not repeats:
        return []

    # Load the file preserving the _instructions key and any existing entries
    try:
        with CUSTOM_WORDS_PATH.open("r", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return []

    existing_keys_lower = {k.lower() for k in data}
    actions: list[str] = []

    for heard, count, samples in repeats:
        if count < AUTO_APPLY_THRESHOLD:
            continue
        if heard.lower() in existing_keys_lower:
            continue  # already in the file — skip
        # Add it with an empty value (= 'strip this hallucination at start of dictation')
        data[heard] = ""
        existing_keys_lower.add(heard.lower())
        msg = (
            f"auto-added '{heard}' to custom_words.json (empty value); "
            f"saw it as a start-of-dictation hallucination {count} times"
        )
        actions.append(msg)
        append_action_log(msg)

    if actions:
        # Write the file back, preserving JSON formatting roughly the same
        try:
            with CUSTOM_WORDS_PATH.open("w", encoding="utf-8") as f:
                json.dump(data, f, indent=4, ensure_ascii=False)
                f.write("\n")
        except OSError as e:
            append_action_log(f"FAILED to write custom_words.json: {e}")
            return []

    return actions


def main() -> int:
    parser = argparse.ArgumentParser(description="Personal Whisper Coach")
    parser.add_argument(
        "--auto-apply",
        action="store_true",
        help="Auto-add high-confidence hallucination fixes to custom_words.json. "
             "Skips silently if today's run already ran.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Suppress the rendered report on stdout (still writes it to disk).",
    )
    args = parser.parse_args()

    if args.auto_apply and already_ran_today():
        # Today's auto-apply already happened — nothing to do
        if not args.quiet:
            print(f"Coach already ran today ({LAST_RUN_PATH}). Skipping.")
        return 0

    since = datetime.now() - timedelta(days=LOOKBACK_DAYS)
    entries = load_entries(since=since)

    actions: list[str] = []
    if args.auto_apply:
        actions = auto_apply_high_confidence_fixes(entries)
        # Re-load custom words AFTER auto-apply so the report reflects the new state
        # (otherwise the report says 'add this' for things we just added).

    report = render_report(entries)
    if actions:
        # Prepend an auto-apply banner so the user sees what we changed at a glance
        banner = ["", "## Auto-applied this run", ""]
        for a in actions:
            banner.append(f"- {a}")
        banner.append("")
        report = report.split("\n", 4)
        # Insert after the first 4 header lines
        report = "\n".join(report[:4] + banner + [report[4]])

    REPORT_PATH.write_text(report, encoding="utf-8")

    if args.auto_apply:
        mark_ran_today()

    if not args.quiet:
        print(f"Report written to: {REPORT_PATH}")
        if actions:
            print(f"Auto-applied {len(actions)} fix(es) to custom_words.json:")
            for a in actions:
                print(f"  - {a}")
        print()
        print(report)

    return 0


if __name__ == "__main__":
    sys.exit(main())
