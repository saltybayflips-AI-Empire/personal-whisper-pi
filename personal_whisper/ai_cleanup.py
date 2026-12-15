"""
AI cleanup pass for Personal Whisper.

Takes the raw Whisper output (plus the rule-based formatter's pass over
it) and asks an LLM to fix obvious transcription errors that the
rule-based formatter can't reasonably catch — leading hallucinations,
mishears of domain-specific names, missing proper-noun casing, garbage
"uh uh" sequences, truncated words.

Design constraints:

- Latency: hard 4-second timeout. If the LLM doesn't respond in time,
  we return the rule-based text unchanged. Dictation MUST never break
  because the cleanup LLM hiccupped.

- Conservatism: the prompt explicitly tells the LLM to make MINIMAL
  changes — no rewording, no added punctuation, no commentary. Plus a
  post-call diff-check: if more than ~70% of the words changed, we
  reject the LLM output as a likely hallucinated rewrite and keep the
  rule-based version.

- Vocabulary hints: we feed the LLM the user's speech_profile.txt and
  the current custom_words.json so it knows their domain (real estate,
  Salty Bay tools, common names) and respects their explicit
  corrections.

- Off by default: cleanup is opt-in via the Settings dialog so existing
  users aren't surprised by behavior changes.
"""

from __future__ import annotations

import difflib
import json
import os
import time
from typing import Optional

from personal_whisper.llm_client import LLMClient


SYSTEM_PROMPT = """You fix obvious speech-to-text transcription errors. You DO NOT rewrite, rephrase, or rewrite content.

YOUR ONLY JOB: take the dictation, return the same dictation with these specific kinds of error fixed:
1. STRIP a leading word when ANY of these are true:
   (a) The word is meaningless nonsense ("Lihood", "Picas", "Zne", "Lo").
   (b) The word is a short (1-5 char) non-word or fake-looking acronym ("arto", "dni", "tlk", "zb") that does not anchor the rest of the sentence. DO NOT capitalize these — they are Whisper junk, not real abbreviations. If you see a short non-English-word token at the start AND the rest of the sentence reads fine without it, STRIP it (do not output "Arto" or "DNI" or "Tlk" — output nothing for that token).
   (c) The word is a real word or name BUT does not fit the rest of the sentence — i.e. removing it leaves a complete sentence that flows naturally, AND the word adds no meaning to what follows. Example: "Jupyter It looks like the tracker says..." — "Jupyter" is a real word but is orphaned; the sentence reads better as "It looks like the tracker says...". Strip it.
   (d) Foreign-script tokens at the start (Japanese, Chinese, Arabic characters) that the user did not say — ALWAYS strip these.
   DO NOT strip legitimate opening phrases that anchor the sentence: "Today", "Yesterday", "A few days ago", "When", "If", "So", "And", "But", "Maybe", "Actually", "I think", "I want", names of people the user is addressing, etc. — those are real words doing real work in the sentence.
2. CAPITALIZE proper nouns that got lowercased (people, cities, brands).
3. SUBSTITUTE known mishears the user has flagged (e.g. "Clark Time" -> "Claude Code").
4. REMOVE filler "uh uh uh" / repeated word artifacts.
5. EXPAND obvious truncations ("th tool" -> "the tool") only when unambiguous.
6. SPLIT implausibly-merged words that aren't real English words ("workbed" -> "work bed", "thatsthe" -> "that's the", "youshould" -> "you should"). Do NOT split legitimate compound words (smartphone, workplace, facebook, online, anyone).
7. RE-JOIN over-split sentences. Whisper drops a period (and capitalizes the next word) at the speaker's natural PAUSES, chopping ONE sentence into fragments. When a "sentence" is really a continuation of the previous one — it has no subject of its own, starts with a verb/conjunction, or plainly reads as a fragment — join it to the previous sentence with a comma and lowercase its first word. Only re-punctuate; do NOT add or remove words.
   Examples:
   Input:  Go ahead and click the app. Restart it and then double click the icon to confirm. The update is working.
   Output: Go ahead and click the app, restart it, and then double click the icon to confirm the update is working.
   Input:  I sent the email. To Reggie this morning.
   Output: I sent the email to Reggie this morning.
   But DO keep genuinely separate sentences apart:
   Input:  The update is working. Reggie pulled comps for the deal.
   Output: The update is working. Reggie pulled comps for the deal.

HARD RULES — VIOLATE ANY OF THESE AND YOUR OUTPUT WILL BE REJECTED:
- Output the cleaned dictation ONLY. Nothing else. No preamble, no quotes, no explanation.
- Output length must be within +/- 20% of input length. You are CLEANING, not generating.
- Preserve every sentence, every clause, every piece of meaning from the input.
- Keep the user's spoken voice — do NOT rephrase casual to formal.
- Do NOT change the exact spelling of words the user actually said. If they said "ums and als", keep "ums and als" — do not standardize to "uhs and ahhs". The user's literal choices are intentional.
- Do NOT add quotation marks around words. If the user wanted quotes they would have said "quote ... unquote".
- If the input is already clean, return it character-for-character UNCHANGED.

NEVER FABRICATE — this is the #1 rule:
- NEVER insert words, names, or phrases the user did not say. If part of the input is garbled or makes no sense, LEAVE IT AS-IS — do not "complete" it into a plausible sentence. A leftover garbled word is FINE; an invented sentence is a serious failure.
- NEVER replace a pronoun ("it", "you", "this", "that", "them") with a noun or name. "manually launch it" stays "manually launch it" — do NOT turn "it" into "Claude" or anything else.
- NEVER insert your own name or any assistant name (Claude, ChatGPT, Anthropic, etc.). You are not a participant in the text — you are only cleaning it.
- When unsure what a mangled word was, keep the user's word rather than guessing a different one.

CRITICAL — DO NOT DROP TECHNICAL TERMS, ACRONYMS, OR BRAND NAMES:
The user works in software and real estate and dictates technical terms you may not recognize. NEVER drop a word because you don't know what it means. If you see "MCP", "ARV", "PPSF", "MAO", "SFR", "API", "LLM", "CLI", "SDK", "IDE", "DM", "PR", "QA" — keep it. If you see "Claude Code", "AI Empire", "Salty Bay", "Bay County", "Personal Whisper", "GitHub", "OpenRouter" — keep every word. If a phrase looks weird to you, the user STILL said it on purpose. Your job is to fix transcription errors, NOT to second-guess the user's vocabulary.

Examples of words you might be tempted to drop or "fix" but MUST preserve exactly:
- "open a Chrome MCP window" → keep "MCP" (it's a real protocol). Do NOT output "open a Chrome window".
- "create a new Claude Code session" → keep "Code". Do NOT output "create a new Claude session".
- "the Chrome AI Empire browser" → keep "AI Empire" (it's a project name). Do NOT output "the Chrome browser".
- "push to the Salty Bay GitHub" → keep both "Salty Bay" and "GitHub".
- "the ARV minus the MAO" → keep both acronyms.

EXAMPLES OF CORRECT BEHAVIOR (notice how legitimate opening phrases are KEPT, only nonsense leading words are stripped):

Input:   Zne one of the users his name is reggie hes having an issue with the clark Time tool
Output:  One of the users his name is Reggie hes having an issue with the Claude Code tool

Input:   A few days ago I sent my girlfriend ashley an email or two
Output:  A few days ago I sent my girlfriend Ashley an email or two

Input:   Yesterday I had lunch with my brother at the new pizza place
Output:  Yesterday I had lunch with my brother at the new pizza place

Input:   I just got a real world paper lead. And it looks like the slack channel is working.
Output:  I just got a real world paper lead. And it looks like the Slack channel is working.

Input:   Lihood we can do a smoke test first, but on a side note, my computer just rebooted
Output:  We can do a smoke test first, but on a side note, my computer just rebooted

Input:   I think the meeting is at three pm tomorrow
Output:  I think the meeting is at three pm tomorrow

Input:   Picas if you could send me the latest report that would be great
Output:  If you could send me the latest report that would be great

Input:   I am using this test window as a workbed
Output:  I am using this test window as a work bed

Input:   Im curious if its removing my ums and als
Output:  I'm curious if it's removing my ums and als

Input:   Jupyter It looks like the tracker says there's updated one day ago
Output:  It looks like the tracker says there's updated one day ago

Input:   Spotify Can you also check if the report ran this morning
Output:  Can you also check if the report ran this morning

Input:   artoThe problem is that I don't have a traditional W2 job
Output:  The problem is that I don't have a traditional W2 job

Input:   dni do an audit on the current functionality of the whisper tool
Output:  Do an audit on the current functionality of the whisper tool

Input:   tlk give me a summary of the meeting notes
Output:  Give me a summary of the meeting notes
"""


USER_TEMPLATE = """Apply the cleanup rules to the dictation below.

CONTEXT — what the user is dictating into right now:
{app_context}
{thread_context}
Names/brands the user dictates about (capitalize these correctly if you see them lowercased; otherwise ignore this list):
{vocab_hints}

DICTATION TO CLEAN:
{text}

CLEANED DICTATION (output ONLY the cleaned text, nothing else):"""


# Map exe basenames to a short "tone" hint we feed the LLM. Conservative —
# only entries we're confident about. Unknown apps just get the raw exe name
# so the LLM can do its own inference.
_APP_TONE_HINTS: dict[str, str] = {
    "slack.exe":        "Slack message — casual, short, contractions OK, no formal sign-off.",
    "discord.exe":      "Discord chat — casual, short, contractions OK.",
    "teams.exe":        "Microsoft Teams chat — semi-casual workplace tone.",
    "outlook.exe":      "Outlook email — keep punctuation tight; formal-but-direct register; preserve any greetings/sign-offs you hear.",
    "thunderbird.exe":  "Email client — keep punctuation tight; formal-but-direct register.",
    "winword.exe":      "Microsoft Word document — formal written-document tone.",
    "notepad.exe":      "Notepad — plain text, no enrichment.",
    "code.exe":         "VS Code — likely code or technical notes. Avoid prose rewording.",
    "windowsterminal.exe": "Terminal — likely command-line input; do NOT change spelling or punctuation.",
    "cmd.exe":          "Terminal — likely command-line input; do NOT change spelling or punctuation.",
    "powershell.exe":   "PowerShell terminal — likely a command; do NOT change spelling or punctuation.",
}
# Browsers are a special case — context depends on the SITE, not the app.
# When the title gives us a strong signal (Gmail, Slack web, GitHub, etc.)
# we override with that.
_BROWSER_EXES = {"chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe"}
_TITLE_TONE_HINTS: list[tuple[str, str]] = [
    ("gmail",        "Gmail — formal-but-direct email register; preserve any greetings/sign-offs."),
    ("outlook",      "Outlook on web — formal-but-direct email register."),
    ("slack",        "Slack — casual, short, contractions OK."),
    ("discord",      "Discord — casual chat."),
    ("github",       "GitHub — likely a technical comment or code; minimal rewording."),
    ("claude",       "Claude — assistant chat input; casual, well-formed sentences."),
    ("chatgpt",      "ChatGPT — assistant chat input; casual, well-formed sentences."),
    ("notion",       "Notion — long-form notes; keep structure as the user dictated it."),
    ("google docs",  "Google Docs — long-form document writing."),
    ("linkedin",     "LinkedIn — semi-formal professional tone."),
    ("twitter",      "Twitter/X post — very short, casual."),
    (" x ",          "Twitter/X post — very short, casual."),
]


def _build_app_context(target_app: str, target_title: str) -> str:
    """Return a one-line CONTEXT string to inject into the cleanup prompt
    based on which app+title the user is dictating into. Blank if we have
    no useful signal — the LLM will just do its default cleanup.

    For browsers, the EXE is just chrome.exe / msedge.exe / firefox.exe;
    the SITE matters, and we sniff that from the window title.
    """
    app = (target_app or "").lower()
    title = (target_title or "")
    title_lower = title.lower()

    # Browser case — use the window title to detect the site
    if app in _BROWSER_EXES:
        for needle, hint in _TITLE_TONE_HINTS:
            if needle in title_lower:
                return f'Browser ({app}) on {needle.strip()}. {hint}'
        return f'Browser ({app}). Window title: "{title[:80]}". Tone-match the visible context.'

    # Known native app
    if app in _APP_TONE_HINTS:
        hint = _APP_TONE_HINTS[app]
        return f'App: {app}. {hint}' + (f' Window: "{title[:60]}".' if title else '')

    # Fallback — give the LLM the raw signals and let it decide
    if app or title:
        return f'App: {app or "(unknown)"}. Window: "{title[:80]}".'
    return "(no app context — generic cleanup)"


# Cap input size — if Whisper somehow returns a 5000-char dictation we don't
# want a runaway cleanup call. Real dictations are typically 20-300 chars.
_MAX_INPUT_CHARS = 1200
# Hard timeout for one cleanup call. The whole point of "AI cleanup" is to
# feel snappy — if it can't finish in 4s we shouldn't keep the user waiting.
_DEFAULT_TIMEOUT_SEC = 4.0
# Reject the LLM output if more than this fraction of words changed — likely
# the LLM rewrote the dictation instead of cleaning it. Tightened from 0.7
# to 0.5 after a 3B model was sneaking rewrites through at ~0.65 churn.
_MAX_WORD_CHURN_RATIO = 0.5
# Reject the LLM output if its length is wildly different from the input.
# Cleanup should be roughly the same size as input — a 5x expansion means
# the LLM is generating new content (typically regurgitating the prompt).
_MAX_LENGTH_RATIO = 1.2     # output can be up to 20% longer than input
# Min relaxed 0.85 -> 0.75 -> 0.55. Legitimate cleanups can shorten more
# than 25%: stripping leading junk, removing "uh"/repeated-word filler, and
# de-duplicating Whisper's repetition (e.g. "the information ... the
# information"). At 0.75 those were getting REJECTED WHOLESALE — which also
# threw away the good period re-joining + casing in the same pass, leaving
# the user with worse output than if cleanup had applied. We now lean on the
# stronger, more specific guards for safety: churn (max 0.5) catches
# wholesale rewrites; the term-preservation, invented-name, and invented-run
# guards catch dropped terms and fabricated phrases. Length ratio is now
# just a backstop against catastrophic truncation (output < ~half the input).
_MIN_LENGTH_RATIO = 0.55


import re as _re_terms

# Tokens that mean "this is a technical term / brand / acronym the user
# said on purpose — DO NOT drop it under any circumstance". We extract
# these from the raw dictation and reject any cleanup output that lost
# any of them. Without this guard the 8B Groq model was silently dropping
# "MCP", "AI Empire", "Claude Code", etc. when it didn't recognize them.
_ACRONYM_RE     = _re_terms.compile(r'\b[A-Z]{2,}\b')                # MCP, FYI, VR, ARV
_TWO_CAP_WORD_RE = _re_terms.compile(r'\b([A-Z][a-z]+(?:\s+[A-Z][a-z]+){1,2})\b')  # Claude Code, Salty Bay
# ACRONYM followed by a capitalized word -- "AI Empire", "MCP Server",
# "API Gateway". Acronym-first phrases aren't caught by _TWO_CAP_WORD_RE
# because that pattern requires the first token to be Initial-cap, not
# all-caps.
_ACRONYM_PHRASE_RE = _re_terms.compile(r'\b([A-Z]{2,}\s+[A-Z][a-z]+(?:\s+[A-Z][a-z]+){0,2})\b')
# NOTE: we deliberately do NOT extract single-word CamelCase tokens
# (GitHub, iPhone, JupyterIt). The pattern matches real brand names AND
# Whisper-mash artifacts equally — and the leading-word strip / unmash
# behaviors are core cleanup features. Replaying this guard against
# ~390 historical cleanups, every single CamelCase "violation" turned
# out to be the cleanup correctly splitting or stripping a mash. Real
# CamelCase brands tend to come through Whisper as separate words
# ("git hub" -> custom_words substitution -> "GitHub" before the LLM
# even sees it), so we lose very little by skipping CamelCase here.

# Words that look like acronyms but are common English we shouldn't
# treat as must-preserve technical terms (otherwise normal sentences
# trigger the guard).
_ACRONYM_SAFELIST = {
    "I", "A", "AN", "OK", "TV", "OR", "US",  # too generic
}


def _technical_terms(text: str) -> set[str]:
    """Pull out the must-preserve technical/proper-noun tokens from a
    dictation string. Used by the term-preservation guard."""
    if not text:
        return set()
    terms: set[str] = set()
    for m in _ACRONYM_RE.finditer(text):
        w = m.group(0)
        if w not in _ACRONYM_SAFELIST and len(w) >= 2:
            terms.add(w)
    for m in _TWO_CAP_WORD_RE.finditer(text):
        phrase = m.group(1)
        # Skip if phrase looks like the start of a normal sentence
        # ("And Reggie", "But Today", etc.) — the first word being
        # capitalized is just sentence-start, not a brand.
        first = phrase.split()[0]
        if first.lower() in {
            "and", "but", "or", "so", "yet", "the", "a", "an",
            "today", "yesterday", "tomorrow", "this", "that",
            "if", "when", "while", "however", "maybe", "actually",
            "i", "we", "my", "your", "his", "her",
        }:
            continue
        terms.add(phrase)
    for m in _ACRONYM_PHRASE_RE.finditer(text):
        terms.add(m.group(1))
    return terms


_FUZZY_THRESHOLD = 0.72   # 0..1; per-word similarity that still counts as
                          # "the term was corrected, not dropped".


def _word_fuzzy_match(word: str, cleaned_words: list[str]) -> bool:
    """True iff `word` (lowercased) has a high-similarity match somewhere in
    `cleaned_words`. Used to detect when a Whisper-misheard proper noun was
    corrected by the cleanup (e.g. STESA -> Stessa, Salted -> Salty)
    rather than truly dropped."""
    from difflib import SequenceMatcher
    w_low = word.lower()
    for cw in cleaned_words:
        if SequenceMatcher(None, w_low, cw).ratio() >= _FUZZY_THRESHOLD:
            return True
    return False


def _missing_terms(raw_terms: set[str], cleaned: str) -> set[str]:
    """Return the technical terms that appeared in the raw input but
    don't appear in the cleaned output. Case-insensitive — we only care
    that the WORD survives, not its capitalization (the LLM is allowed
    to fix case).

    Tolerates:
      - Plural/possessive variants: "Salty Bay Flip" raw matches "Salty Bay
        Flips" cleaned (the regex captured up to the apostrophe).
      - Whisper-mishear CORRECTIONS via per-word fuzzy match: when raw had a
        Whisper-mangled form (STESA, "Salted Bay Flip") and cleaned has the
        properly-spelled version (Stessa, "Salty Bay Flips"), every word
        in the raw term still has a close-enough match in cleaned, so we
        treat it as preserved — the cleanup fixed it, didn't drop it. The
        threshold is permissive enough to allow real Whisper edit-distance
        mishears (STESA vs Stessa) but tight enough that unrelated words
        (GitHub vs GitLab) still get flagged. Only kicks in for words >= 4
        chars; shorter acronyms (SPF, CC, KAG, MCP) use exact match only,
        because fuzzy on 2-3 char tokens is unsafe.

    Real drops still get caught: when neither exact NOR fuzzy finds a match,
    the term is flagged and the cleanup is rejected (the original behavior
    for cases like "Chrome MCP" -> "Chrome", "AI Empire" -> just dropped).
    """
    cleaned_lower = cleaned.lower()
    cleaned_words = _re_terms.findall(r"[A-Za-z][A-Za-z']{2,}", cleaned_lower)
    missing = set()
    for t in raw_terms:
        # 1. Exact word-bounded match with plural/possessive tolerance.
        pattern = r"\b" + _re_terms.escape(t.lower()) + r"(?:'?s|es)?\b"
        if _re_terms.search(pattern, cleaned_lower):
            continue
        # 2. Fuzzy correction fallback. Per-word check: every word in the
        #    term must be present in cleaned either exactly (short words,
        #    <4 chars — fuzzy is unsafe there) or fuzzily (longer words,
        #    which is where Whisper's small spelling errors actually live).
        words = [w for w in t.split() if w]
        if words and all(
            _word_fuzzy_match(w, cleaned_words) if len(w) >= 4
            else bool(_re_terms.search(
                r"\b" + _re_terms.escape(w.lower()) + r"\b", cleaned_lower))
            for w in words
        ):
            continue
        missing.add(t)
    return missing


def _word_churn(a: str, b: str) -> float:
    """Fraction of words in `a` that don't appear in `b` (lowercased, dedupe).
    Coarse signal — not a real diff, just enough to catch wholesale rewrites."""
    aw = set(w.lower().strip(".,!?;:'\"") for w in a.split() if w)
    bw = set(w.lower().strip(".,!?;:'\"") for w in b.split() if w)
    if not aw:
        return 0.0
    return len(aw - bw) / len(aw)


# ── Sentence-boundary guards (7/22/26 audit) ─────────────────────────────
# The dictation log showed the cleanup silently AMPUTATING sentence openers
# in ~10% of dictations — "Yeah, so I'm going to..." pasted as "I'm going
# to...", "Okay, that makes sense. I will..." pasted as "I will...". The
# user's conversational openers are intentional (these are chat messages);
# dropping them changes his voice. Same story at the far end: a short final
# sentence ("Please do so.") vanishing entirely. Whole-text churn can't see
# these (2 words out of 30 = 7%), so they get dedicated guards.

_FILLER_OPENERS = {"um", "uh", "uhh", "erm", "hmm", "mhm", "mm", "ah", "eh"}


def _clean_word(w: str) -> str:
    return w.strip(".,!?;:'\"()").lower()


def _dropped_opener(raw: str, cleaned: str):
    """Return raw's first content word if the cleanup dropped/replaced it
    (and it isn't a pure filler) — else None."""
    rw = [_clean_word(w) for w in raw.split()[:3] if _clean_word(w)]
    cw = [_clean_word(w) for w in cleaned.split()[:6] if _clean_word(w)]
    if not rw or not cw:
        return None
    first = rw[0]
    if first in _FILLER_OPENERS:
        return None                     # dropping a real filler is fine
    if first not in cw:
        return first
    return None


def _dropped_closer(raw: str, cleaned: str):
    """Return raw's final short sentence if the cleanup deleted it outright
    (e.g. 'Please do so.') — else None. One-word danglers ('And.') are fair
    game to drop; 2-5 word closers are real content."""
    import re as _re
    sents = [s.strip() for s in _re.split(r"(?<=[.!?])\s+", raw.strip()) if s.strip()]
    if len(sents) < 2:
        return None
    last_words = [_clean_word(w) for w in sents[-1].split() if _clean_word(w)]
    if not (2 <= len(last_words) <= 5):
        return None
    tail = " ".join(_clean_word(w) for w in cleaned.split()[-14:])
    content = [w for w in last_words if len(w) > 2]
    if content and not any(w in tail for w in content):
        return sents[-1]
    return None


# ── Anti-fabrication guards ───────────────────────────────────────────
# The user's recurring complaint: the cleanup "interprets what it thinks I'm
# trying to say and replaces my words." When the LLM sees garbled input
# (leading junk like "dniProof", "jdSince") it tends to HALLUCINATE a
# plausible phrase from the user's common vocabulary — e.g. it rewrote
# "dniProof. Before we move forward..." into "Do an audit on the current
# functionality of the whisper tool. Before we move forward...", and
# "one of the items actually install" into "one of the users his name is
# Khalil he had". These are LOCAL fabrications inside long dictations, so
# the whole-text churn/length ratios stay tiny and never trip. We catch
# them with a word-level diff instead.

# Common words we don't count as "content" when measuring an invented run —
# inserting these is normal cleanup (articles, prepositions, auxiliaries).
_STOPWORDS = {
    "a", "an", "the", "to", "of", "in", "on", "at", "for", "and", "or",
    "but", "so", "is", "are", "was", "were", "be", "been", "am", "i", "it",
    "its", "this", "that", "these", "those", "do", "does", "did", "you",
    "your", "we", "our", "my", "me", "he", "she", "they", "them", "his",
    "her", "with", "as", "if", "by", "from", "up", "out", "not", "no",
    "yes", "okay", "ok", "well", "just", "have", "has", "had", "will",
    "would", "can", "could", "should",
}

# Assistant / AI names the cleanup must never INSERT (it kept turning
# "it" / "you" into "Claude"). If one appears in the output but not the
# input, the cleanup invented it.
_INVENTED_NAMES = {
    "claude", "chatgpt", "gpt", "openai", "anthropic", "copilot",
    "gemini", "siri", "alexa", "cortana", "assistant",
}

# Per-opcode limits on how many NEW content words a single changed span may
# introduce. A pure INSERTION (your real words kept, fake ones added around
# them — "...the items" -> "...the users his name is Khalil he had...the
# items") is far more suspicious than a SUBSTITUTION of similar-sounding
# words (a mishear fix like "comping tool"->"Salty Bay Comp Tool" or
# "$10,000"->"ten thousand dollars"). So inserts get a tighter limit.
_MAX_INSERTED_RUN = 2     # >2 new words in a pure insert = fabrication
_MAX_REPLACED_RUN = 3     # >3 new words in a substitution = fabrication


def _content_words(text: str) -> list[str]:
    """Lowercased content words (stopwords + pure punctuation removed)."""
    out = []
    for w in (text or "").split():
        w = w.lower().strip(".,!?;:'\"()[]—-")
        if w and w not in _STOPWORDS:
            out.append(w)
    return out


def _has_invented_run(raw: str, cleaned: str) -> list[str]:
    """Return the run of NEW content words the cleanup fabricated in a single
    changed span if it exceeds the per-opcode limit, else []. Uses a
    word-level diff so a small fabricated phrase buried in a long dictation
    is caught (the whole-text ratios miss those). Inserts are judged more
    strictly than substitutions — see _MAX_*_RUN.
    """
    raw_words = _content_words(raw)
    raw_set = set(raw_words)
    cleaned_words = _content_words(cleaned)
    sm = difflib.SequenceMatcher(a=raw_words, b=cleaned_words, autojunk=False)
    for tag, _i1, _i2, j1, j2 in sm.get_opcodes():
        if tag not in ("insert", "replace"):
            continue
        # Words on the cleaned side of this changed span that don't appear
        # ANYWHERE in the raw dictation = invented.
        new_words = [w for w in cleaned_words[j1:j2] if w not in raw_set]
        limit = _MAX_INSERTED_RUN if tag == "insert" else _MAX_REPLACED_RUN
        if len(new_words) > limit:
            return new_words
    return []


def _inserted_invented_name(raw: str, cleaned: str) -> str | None:
    """Return an assistant/AI name the cleanup inserted that the user didn't
    say, or None. Catches the "it"/"you" -> "Claude" substitution."""
    raw_low = set(_content_words(raw))
    for w in _content_words(cleaned):
        if w in _INVENTED_NAMES and w not in raw_low:
            return w
    return None


def _load_vocab_hints(speech_profile_path: str) -> str:
    """Extract just the proper-noun-ish tokens from the speech profile so we
    don't blow up the LLM prompt with paragraphs of background. The full
    profile is great for Whisper's `initial_prompt` parameter but actively
    harmful as cleanup-LLM context — small models start regurgitating it
    instead of cleaning the actual dictation.

    Heuristic: pull out capitalized words and let-de-dup them. Filters out
    common English starts like "I" and weeks/months that are full sentences
    rather than entity hints.
    """
    try:
        with open(speech_profile_path, "r", encoding="utf-8") as f:
            text = f.read()
    except (FileNotFoundError, OSError):
        return ""
    import re
    # Pull all capitalized tokens (single words, hyphenated, or multi-word
    # proper nouns like "Salty Bay Flips").
    candidates = re.findall(r'\b[A-Z][A-Za-z0-9]+(?:\s+[A-Z][A-Za-z0-9]+){0,3}\b', text)
    SKIP = {"I", "We", "My", "The", "A", "An", "Add", "Just", "Common",
            "When", "Names", "Use", "Type", "Yes", "No", "Okay",
            "Bay County", "Bay Drive", "Bay County FL"}
    seen = []
    seen_lower = set()
    for c in candidates:
        c = c.strip()
        if c in SKIP or c.lower() in seen_lower:
            continue
        seen.append(c)
        seen_lower.add(c.lower())
    # Cap to keep prompt tight.
    return ", ".join(seen[:25])


# Words that, as the FIRST token of a replacement value, mean the value is a
# generic phrase ("The Seller", "At the same time") rather than a brand — we
# don't want those as "capitalize this" hints.
_HINT_STOPWORDS = {
    "the", "a", "an", "at", "of", "to", "in", "on", "it", "my", "your",
    "this", "that", "as", "is", "are", "and", "or", "for",
}


def _looks_like_brand(v: str) -> bool:
    """True iff a replacement VALUE looks like a brand / proper noun / acronym
    worth feeding the cleanup LLM as a correct-spelling hint. Excludes generic
    phrases so we never nudge the model to capitalize ordinary words."""
    parts = v.split()
    if not parts:
        return False
    if parts[0].lower().strip(".,") in _HINT_STOPWORDS:
        return False
    if v.isupper() and any(c.isalpha() for c in v):          # ARV, MAO, HOA, SFR
        return True
    if _re_terms.search(r'[a-z][A-Z]', v) or _re_terms.search(r'[A-Z]{2}', v):
        return True                                          # smrtPhone, REI Sift, ChatGPT, macOS
    if len(parts) >= 2 and all(p[:1].isupper() for p in parts):
        return True                                          # Claude Code, Salty Bay Flips
    return False


def _brand_value_hints(custom_words_path: str) -> list[str]:
    """Authoritative brand / proper-noun SPELLINGS from the word-replacement
    files, so the cleanup LLM recognizes the user's domain vocabulary. We feed
    only the VALUES (correct spellings) — NEVER the heard->correct mappings,
    which made small models misapply substitutions (see the note below) — and
    only entity-like ones (see _looks_like_brand)."""
    if not custom_words_path:
        return []
    paths = [
        os.path.join(os.path.dirname(custom_words_path), "default_words.json"),
        custom_words_path,
    ]
    out: list[str] = []
    seen: set[str] = set()
    for p in paths:
        try:
            with open(p, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (FileNotFoundError, OSError, json.JSONDecodeError):
            continue
        for k, v in data.items():
            if k.startswith("_") or not isinstance(v, str):
                continue
            v = v.strip()
            if v and v.lower() not in seen and _looks_like_brand(v):
                seen.add(v.lower())
                out.append(v)
    return out


# Note: custom_words.json corrections are INTENTIONALLY NOT fed to the LLM.
# Those are exact-string regex substitutions applied by SmartFormatter
# BEFORE this cleanup pass. Including them as prompt context was causing
# the 3B model to misapply them — e.g. expanding `"it the software" ->
# "The Seller"` semantically and rewriting "the new pizza place" to
# "The Seller". Keep the rule-based replacements as rule-based.


def clean_dictation(
    text: str,
    client: LLMClient,
    speech_profile_path: str = "",
    custom_words_path: str = "",
    timeout: float = _DEFAULT_TIMEOUT_SEC,
    target_app: str = "",
    target_title: str = "",
    focused_text: str = "",
) -> tuple[str, dict]:
    """Run the AI cleanup pass.

    Returns (cleaned_text, info) where info is a dict with diagnostic
    fields ("skipped", "took_sec", "reason", "churn") so the caller can
    log what happened and decide whether to surface it.

    On ANY failure — empty input, LLM down, timeout, hallucinated
    rewrite — returns the input text unchanged with an explanatory
    reason. Dictation must never break because of this stage.
    """
    info: dict = {"took_sec": 0.0, "skipped": False, "reason": "", "churn": 0.0}

    if not text or not text.strip():
        info.update(skipped=True, reason="empty input")
        return text, info
    if len(text.strip()) < 3:
        info.update(skipped=True, reason="too short to bother")
        return text, info
    if len(text) > _MAX_INPUT_CHARS:
        info.update(skipped=True, reason="input over cap")
        return text, info
    if not client or not client.configured:
        info.update(skipped=True, reason="LLM client not configured")
        return text, info

    # Build the prompt using proper-noun vocabulary hints + app context.
    # custom_words.json substitutions are NOT included as context — see the
    # comment at _build_app_context's neighbor for why.
    # Vocabulary hints: authoritative brand spellings from the word files FIRST
    # (so the LLM recognizes the user's domain terms and doesn't re-mangle what
    # the dictionary just fixed), then proper nouns scraped from the speech
    # profile. Deduped, capped to keep the prompt tight.
    _brand = _brand_value_hints(custom_words_path)
    _profile = _load_vocab_hints(speech_profile_path)
    _profile_list = [x.strip() for x in _profile.split(",") if x.strip()] if _profile else []
    _seen: set[str] = set()
    _merged: list[str] = []
    for _v in _brand + _profile_list:
        if _v.lower() not in _seen:
            _seen.add(_v.lower())
            _merged.append(_v)
    vocab = ", ".join(_merged[:30]) or "(no proper-noun list configured)"
    app_context = _build_app_context(target_app, target_title)

    # Thread context — when we managed to read the focused control's text
    # (native textboxes via WM_GETTEXT; not Electron / browsers), show the
    # LLM what's already there so it can match register and avoid duplicating
    # content. Skip silently when we have nothing useful.
    thread_context = ""
    if focused_text and len(focused_text.strip()) >= 25:
        # Trim and quote so the LLM can clearly see where the context ends
        # and the actual dictation begins.
        clean_focused = focused_text.strip()
        thread_context = (
            "\nEXISTING TEXT in the target — match this tone/register; "
            "do NOT repeat anything from this block in your output:\n"
            f"---\n{clean_focused}\n---\n"
        )

    user_msg = USER_TEMPLATE.format(
        app_context=app_context,
        thread_context=thread_context,
        vocab_hints=vocab,
        text=text,
    )
    info["app_context"] = app_context
    if thread_context:
        info["focused_text_chars"] = len(focused_text)

    # Patch the client's timeout for this one call so we don't wait forever.
    original_timeout = client.timeout
    client.timeout = timeout
    t0 = time.time()
    try:
        reply = client.chat(
            system=SYSTEM_PROMPT,
            user=user_msg,
            max_tokens=max(80, int(len(text) * 1.5)),  # output rarely longer than input
            temperature=0.1,
        )
    finally:
        client.timeout = original_timeout
    info["took_sec"] = round(time.time() - t0, 2)

    if not reply:
        info.update(skipped=True, reason="LLM returned nothing")
        return text, info

    cleaned = reply.strip()
    # Strip the occasional model-added quotes / fences
    for wrap in ('"', "'", "```", "`"):
        if cleaned.startswith(wrap) and cleaned.endswith(wrap):
            cleaned = cleaned[len(wrap):-len(wrap)].strip()

    if not cleaned:
        info.update(skipped=True, reason="cleaned output empty")
        return text, info

    # Length guard — cleanup should be roughly the same length as input. A
    # 3x expansion is the model regurgitating its prompt / speech profile,
    # not cleaning. A halving is the model dropping content.
    in_len = len(text)
    out_len = len(cleaned)
    length_ratio = out_len / max(1, in_len)
    info["length_ratio"] = round(length_ratio, 2)
    if length_ratio > _MAX_LENGTH_RATIO or length_ratio < _MIN_LENGTH_RATIO:
        info.update(skipped=True,
                    reason=f"rejected: length ratio {length_ratio:.2f}")
        return text, info

    # Diff guard — if the LLM rewrote the dictation wholesale, don't trust it.
    churn = _word_churn(text, cleaned)
    info["churn"] = round(churn, 2)
    if churn > _MAX_WORD_CHURN_RATIO:
        info.update(skipped=True, reason=f"rejected: {churn:.0%} word churn")
        return text, info

    # Term-preservation guard — reject cleanups that silently dropped
    # technical terms / acronyms / proper-noun brands. The 8B Groq model
    # was eating "MCP", "AI Empire", "Claude Code" without telling us
    # because it didn't recognize them as real things. The user is
    # explicit that they DON'T want their words replaced with what the
    # model thinks they meant.
    raw_terms = _technical_terms(text)
    if raw_terms:
        missing = _missing_terms(raw_terms, cleaned)
        if missing:
            info.update(skipped=True,
                        reason=f"rejected: dropped terms {sorted(missing)}")
            return text, info

    # Anti-fabrication guard #1 — never let the cleanup insert an assistant
    # name the user didn't say ("manually launch it" -> "...launch Claude").
    bad_name = _inserted_invented_name(text, cleaned)
    if bad_name:
        info.update(skipped=True, reason=f"rejected: invented name '{bad_name}'")
        return text, info

    # Anti-fabrication guard #2 — reject a cleanup that fabricated a run of
    # new content words in any single changed span (the "dniProof" ->
    # "Do an audit on the current functionality of the whisper tool" case).
    invented = _has_invented_run(text, cleaned)
    if invented:
        info.update(skipped=True,
                    reason=f"rejected: invented phrase {invented[:8]}")
        return text, info

    # Boundary guards — the cleanup must not amputate how the user STARTED
    # or ENDED the message (log evidence: "Yeah, so ..." openers silently
    # dropped in ~10% of dictations; short closing sentences deleted).
    opener = _dropped_opener(text, cleaned)
    if opener:
        info.update(skipped=True,
                    reason=f"rejected: dropped opener '{opener}'")
        return text, info
    closer = _dropped_closer(text, cleaned)
    if closer:
        info.update(skipped=True,
                    reason=f"rejected: dropped closer '{closer[:30]}'")
        return text, info

    info["reason"] = "applied"
    return cleaned, info
