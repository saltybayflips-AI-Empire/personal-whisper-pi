# How to keep Personal Whisper improving

Personal Whisper itself doesn't *learn* in the autonomous-AI sense — the underlying Whisper model is fixed. What gets better over time is the layer **around** the model: `personal_whisper/custom_words.json`, the rules in `personal_whisper/text_formatter.py`, and the priming text in `personal_whisper/speech_profile.txt`. Every fix lands there.

There are two ways to drive that loop. **Use whichever fits the moment.**

## 1. The pure-pattern report (fast, no AI)

Every Ctrl+Space release writes a JSON line to `~/.personal_whisper/dictation_log.jsonl` with the raw Whisper output, the formatted output, audio length, and any flags the formatter raised.

Run the coach to turn that log into a report:

```
python coach.py
```

That writes `coach_report.md` in this folder, listing:

- **Words to add to `custom_words.json`** — anything Whisper hallucinated at the start of multiple dictations
- **Suspicious dictations** — long audio with very few words (mic / model issues)
- **Empty transcriptions and formatter drops** — places we lost text entirely

Open the report, edit `personal_whisper/custom_words.json` to apply the suggestions, save. The formatter reloads `custom_words.json` on every dictation so changes take effect immediately — no restart needed.

## 2. The Claude Code review session (deep, no per-dictation cost)

When the report flags something the rules can't handle on their own — or when transcriptions feel "off" in a way you can't quite name — open this folder in **Claude Code** and use this prompt:

> Read `~/.personal_whisper/dictation_log.jsonl` (the last ~50 entries are enough), look for patterns where the formatted text is wrong even after `custom_words.json` ran, and propose concrete fixes. For each fix tell me:
> 1. What the bug is (paste the offending log entry)
> 2. Whether the fix is a `custom_words.json` entry, a `text_formatter.py` rule, or a `speech_profile.txt` change
> 3. The exact diff or JSON addition
>
> When I approve, apply the changes and commit them with a clear message.

Claude reads the audit log, finds patterns the pure-pattern script misses (homophone confusion, weird grammar, capitalization edge cases), and proposes fixes you can accept or push back on. Costs nothing per dictation — it uses the Claude Code subscription you already have.

## 3. Adding fixes manually

If you spot a single bad transcription and just want to silence it:

```jsonc
// personal_whisper/custom_words.json
{
    "_instructions": "...",
    "clawed":  "Claude",       // heard "clawed", correct to "Claude"
    "leans":   "",             // strip "leans" (whisper hallucination)
    "picas":   ""              // strip "Picas" / "PicasOkay" / etc.
}
```

- **Empty value** = strip the word entirely (good for hallucinations Whisper invents).
- **Non-empty value** = replace heard text with correct text.
- Matching is case-insensitive at word boundaries, with a special rule that empty-value entries also catch glued-CamelCase cases like `PicasOkay`.

After saving, the next dictation picks up the change.

## When NOT to add a rule

- **One-off mistakes** — Whisper hears something wrong once and never again. Adding a rule for it just clutters the file.
- **Real ambiguous words** — if "their" / "there" only come out wrong in some grammar contexts, that's a Claude Code review job (`text_formatter.py` rule), not a `custom_words.json` entry.
- **Transcriptions that were just spoken unclearly** — diction issue, not a tool issue. Try again.

## A reasonable cadence

- **Quick triage** — when you notice something weird, paste a few `dictation_log.jsonl` lines into a Claude chat (any chat, not necessarily Claude Code) with "this transcription was wrong, what's a good fix?"
- **Weekly** — run `python coach.py`, glance at the report, add the obvious `custom_words.json` entries
- **Monthly** — open Claude Code in this folder, run the long-form review prompt above, accept the deeper fixes
