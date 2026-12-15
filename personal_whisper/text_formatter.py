"""
Smart text formatting post-processor for Personal Whisper.
Handles: filler word/phrase removal, capitalization fixes, custom vocabulary, and cleanup.
Tuned on real dictation output for natural, clean text.
"""

import json
import os
import re


# === Single filler words (removed entirely) ===
FILLER_WORDS = [
    r"\bum+\b",
    r"\buh+\b",
    r"\bah+\b",
    r"\beh+\b",
    r"\bhmm+\b",
    r"\bhuh\b",
    r"\bmm+\b",
]

# === Filler phrases (removed entirely) ===
# These are common dictation fillers that add no meaning
FILLER_PHRASES = [
    r"^okay,?\s*so\s+",
    r"\bokay,?\s*so\b",
    r"\bso basically\b",
    r"\byou know what I mean\b",
    r"\byou know what i mean\b",
    r"\bif that makes sense\b",
    r"\bI don'?t know what the word is\b",
    r"\bI don'?t know\b(?=\s*,)",
    r"\byou know\b(?=\s*,)",
    r"\bI mean\b(?=\s*,)",
    r"\bbasically\b(?=\s*,)",
    r"\bactually\b(?=\s*,)",
    r"\bliterally\b(?=\s*,)",
    r"\blike\b(?=\s*,)",
    r"\bkind of like\b",
    r"\bsort of like\b",
    r"\bthings like and\b",
    r"\blike and\b",
]

# === Voice commands (optional, off by default) ===
VOICE_COMMANDS = {
    r"\bperiod\b": ".",
    r"\bfull stop\b": ".",
    r"\bcomma\b": ",",
    r"\bquestion mark\b": "?",
    r"\bexclamation mark\b": "!",
    r"\bexclamation point\b": "!",
    r"\bcolon\b": ":",
    r"\bsemicolon\b": ";",
    r"\bdash\b": " -- ",
    r"\bhyphen\b": "-",
    r"\bellipsis\b": "...",
    r"\bopen quote\b": '"',
    r"\bclose quote\b": '"',
    r"\bopen paren\b": "(",
    r"\bclose paren\b": ")",
    r"\bnew line\b": "\n",
    r"\bnewline\b": "\n",
    r"\bnew paragraph\b": "\n\n",
    r"\bat sign\b": "@",
    r"\bhash\b": "#",
    r"\bdollar sign\b": "$",
    r"\bpercent sign\b": "%",
    r"\bampersand\b": "&",
    r"\bforward slash\b": "/",
}

# === Number words to digits ===
NUMBER_WORDS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4",
    "five": "5", "six": "6", "seven": "7", "eight": "8", "nine": "9",
    "ten": "10", "eleven": "11", "twelve": "12", "thirteen": "13",
    "fourteen": "14", "fifteen": "15", "sixteen": "16", "seventeen": "17",
    "eighteen": "18", "nineteen": "19", "twenty": "20", "thirty": "30",
    "forty": "40", "fifty": "50", "sixty": "60", "seventy": "70",
    "eighty": "80", "ninety": "90", "hundred": "100", "thousand": "1000",
}


class SmartFormatter:
    """Post-processes transcribed text with smart formatting."""

    # Path to the user's vocabulary file. Editable; takes precedence over defaults.
    _CUSTOM_WORDS_PATH = os.path.join(os.path.dirname(__file__), "custom_words.json")
    # Path to shipped defaults — common abbreviation expansions, well-known
    # Whisper mishears (Ollama variants, GitHub, JavaScript), and a small
    # set of recurring leading hallucinations. User entries override these.
    _DEFAULT_WORDS_PATH = os.path.join(os.path.dirname(__file__), "default_words.json")
    # Snippets / text-expansion: { "trigger phrase": "expansion" }. Applied as a
    # whole-phrase, case-insensitive pass before filler removal so a spoken
    # trigger ("insert my email") becomes its expansion. Separate from the
    # mishear dictionary so multi-word triggers are first-class.
    _SNIPPETS_PATH = os.path.join(os.path.dirname(__file__), "snippets.json")

    def __init__(self, remove_fillers=True, apply_voice_commands=False,
                 smart_capitalize=True, format_numbers=False):
        self.remove_fillers = remove_fillers
        self.apply_voice_commands = apply_voice_commands
        self.smart_capitalize = smart_capitalize
        self.format_numbers = format_numbers
        self._custom_words = self._load_custom_words()
        self._snippets = self._load_snippets()

    @classmethod
    def _load_custom_words(cls):
        """Load word replacements. Layered: shipped defaults first (so we
        always know about "btw" / "git hub" / common mishears), then the
        user's custom_words.json on top so any user override wins.

        Both files use the same JSON shape: { "heard": "replacement", ... }.
        Keys starting with "_" are treated as comments and skipped.
        """
        merged: dict[str, str] = {}
        for path in (cls._DEFAULT_WORDS_PATH, cls._CUSTOM_WORDS_PATH):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
            except (FileNotFoundError, json.JSONDecodeError):
                continue
            for k, v in data.items():
                if k.startswith("_"):
                    continue
                # Later files (the user file) override earlier (defaults).
                merged[k] = v
        return merged

    def reload_custom_words(self):
        """Reload custom words from disk (call after user adds corrections)."""
        self._custom_words = self._load_custom_words()

    @classmethod
    def _load_snippets(cls):
        """Load text-expansion snippets: { "trigger": "expansion" }. Keys
        starting with "_" are comments. Returns {} when the file is absent
        or only holds instructions."""
        try:
            with open(cls._SNIPPETS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (FileNotFoundError, json.JSONDecodeError, OSError):
            return {}
        return {k: v for k, v in data.items()
                if not k.startswith("_") and isinstance(v, str) and v}

    def reload_snippets(self):
        """Reload snippets from disk (call before each dictation)."""
        self._snippets = self._load_snippets()

    def _apply_snippets(self, text):
        """Expand spoken trigger phrases into their snippet text. Whole-phrase,
        case-insensitive; longest trigger first so 'my work email' wins over
        'email'. Runs before vocabulary substitution and filler removal so the
        expanded text flows through the rest of the pipeline cleanly."""
        if not self._snippets:
            return text
        result = text
        for trigger in sorted(self._snippets, key=len, reverse=True):
            result = re.sub(
                r'\b' + re.escape(trigger) + r'\b',
                lambda m, e=self._snippets[trigger]: e,
                result,
                flags=re.IGNORECASE,
            )
        return result

    def _apply_custom_words(self, text):
        """Replace words using the user's custom vocabulary dictionary."""
        if not self._custom_words:
            return text
        result = text
        for heard, correct in self._custom_words.items():
            result = re.sub(
                r'\b' + re.escape(heard) + r'\b',
                lambda m, r=correct: r,
                result,
                flags=re.IGNORECASE,
            )
        return result

    # Common English words — if the first word isn't in here, it's probably hallucinated
    _COMMON_FIRST_WORDS = {
        "i", "the", "a", "an", "my", "we", "he", "she", "it", "they", "you",
        "this", "that", "these", "those", "there", "here", "what", "when",
        "where", "who", "why", "how", "which", "so", "but", "and", "or",
        "if", "for", "to", "in", "on", "at", "by", "is", "are", "was",
        "were", "be", "been", "do", "does", "did", "have", "has", "had",
        "can", "could", "will", "would", "shall", "should", "may", "might",
        "must", "not", "no", "yes", "yeah", "okay", "ok", "well", "just",
        "also", "even", "still", "already", "now", "then", "first", "last",
        "all", "every", "each", "some", "any", "many", "much", "more",
        "most", "other", "another", "both", "few", "several", "about",
        "after", "before", "because", "since", "while", "during", "until",
        "let", "make", "take", "get", "go", "come", "see", "know", "think",
        "say", "tell", "ask", "try", "need", "want", "like", "look", "find",
        "give", "use", "work", "call", "run", "keep", "put", "set", "check",
        "right", "one", "two", "three", "four", "five", "actually", "basically",
        "however", "maybe", "probably", "really", "very", "pretty", "quite",
        "sometimes", "always", "never", "often", "today", "tomorrow", "yesterday",
        "anyway", "instead", "although", "though", "with", "from", "into",
        "over", "under", "between", "through", "up", "down", "out", "off",
        "back", "around", "again", "our", "your", "his", "her", "its", "their",
    }

    def _strip_hallucinated_first_word(self, text):
        """
        If the first word looks like a hallucination, strip it.

        Detection order:
          1. User-marked hallucination — any key in custom_words.json whose
             replacement is empty acts as "if you see this at the start,
             drop it." Handles both space-separated ('Picas Okay') and the
             glued case ('PicasOkay') without breaking real CamelCase
             words like PowerShell or iPhone.
          2. Heuristic fallback — drop non-ASCII or very-short non-words
             that the user hasn't explicitly listed yet.
        """
        if not text:
            return text

        user_marked_hallucinations = {
            k.lower() for k, v in self._custom_words.items() if not v
        }

        # Stage 1: explicit user-marked hallucination at the start.
        # We do the lookahead manually (rather than via regex with IGNORECASE)
        # because Python's re.IGNORECASE makes [A-Z] match lowercase too —
        # which would over-strip 'Picasso' down to 'so'. By inspecting the
        # character after the matched word ourselves we can distinguish:
        #   'Picas Okay'  -> next char is space     -> strip
        #   'PicasOkay'   -> next char is uppercase -> strip (glued case)
        #   'Picasso'     -> next char is lowercase -> KEEP (real word)
        # Longest hallucination first so a shorter prefix can't shadow a longer one.
        for h in sorted(user_marked_hallucinations, key=len, reverse=True):
            if not h:
                continue
            pattern = r'^\s*' + re.escape(h)
            m = re.match(pattern, text, flags=re.IGNORECASE)
            if not m:
                continue
            after = text[m.end():]
            if not after or after[0].isspace() or after[0] in '.,!?;:':
                text = after.lstrip(' .,!?:;')
                break
            if after[0].isupper():
                # Glued CamelCase case like 'PicasOkay' — strip the prefix
                text = after.lstrip(' .,!?:;')
                break
            # Lowercase letter follows — match is part of a real word, leave it

        words = text.split(None, 1)
        if len(words) < 2:
            return text  # only one word — keep it

        first = words[0].strip(".,!?;:\"'()").lower()

        # If it's in our common words list, it's fine
        if first in self._COMMON_FIRST_WORDS:
            return text

        # If it's a known custom word replacement target, keep it
        if first in {v.lower() for v in self._custom_words.values() if v}:
            return text

        # If it contains non-ASCII characters, it's hallucinated
        if not all(c.isascii() for c in first):
            return words[1].strip() if len(words) > 1 else ""

        # If it's very short (1-2 chars) and not a real word, strip it
        if len(first) <= 2 and first not in {"i", "a", "an", "am", "as", "at",
                                               "be", "by", "do", "go", "he",
                                               "if", "in", "is", "it", "me",
                                               "my", "no", "of", "ok", "on",
                                               "or", "so", "to", "up", "us",
                                               "we"}:
            return words[1].strip() if len(words) > 1 else ""

        # Default: keep it — the user can add it to custom_words.json with
        # an empty replacement to mark it as a hallucination going forward.
        return text

    def process(self, text, profile=None):
        """Apply all enabled formatting to the transcribed text.

        `profile` is an optional per-app override dict (see config
        "app_profiles"). With no profile the behaviour is identical to before.
        Keys: "verbatim" (type exactly what was said — skip fillers, numbers,
        auto-capitalise, trailing period), "remove_fillers" (force off),
        "trailing_period" (force off, e.g. chat apps).
        """
        if not text or not text.strip():
            return ""
        profile = profile or {}
        verbatim = bool(profile.get("verbatim"))
        result = text.strip()

        # Strip hallucinated first word before any other processing
        result = self._strip_hallucinated_first_word(result)

        # Expand snippets / text-expansion triggers (whole-phrase) before
        # vocabulary substitution and filler removal.
        result = self._apply_snippets(result)

        # Apply custom vocabulary first (before any other processing)
        result = self._apply_custom_words(result)

        if self.apply_voice_commands:
            result = self._apply_voice_commands(result)
        if self.remove_fillers and not verbatim and profile.get("remove_fillers", True):
            result = self._remove_fillers(result)
        if self.format_numbers and not verbatim:
            result = self._format_numbers(result)

        result = self._fix_mid_sentence_caps(result)
        result = self._clean_whitespace(result)

        if self.smart_capitalize and not verbatim:
            result = self._smart_capitalize(result)

        # Ensure dictation ends with sentence-ending punctuation — unless the
        # app profile opts out (chat) or it's verbatim (terminal/code).
        if not verbatim and profile.get("trailing_period", True):
            result = self._ensure_trailing_punctuation(result)

        return result.strip() if result else ""

    def _remove_fillers(self, text):
        """Remove filler words and phrases."""
        result = text

        # Remove filler phrases first (longer matches before shorter)
        for pattern in FILLER_PHRASES:
            result = re.sub(pattern, "", result, flags=re.IGNORECASE)

        # Remove single filler words
        for pattern in FILLER_WORDS:
            result = re.sub(pattern, "", result, flags=re.IGNORECASE)

        return result

    def _apply_voice_commands(self, text):
        """Replace voice commands with their text equivalents."""
        result = text
        for pattern, replacement in VOICE_COMMANDS.items():
            result = re.sub(pattern, lambda m, r=replacement: r, result, flags=re.IGNORECASE)
        return result

    def _format_numbers(self, text):
        """Convert spoken number words to digits in simple contexts."""
        result = text
        for word, digit in NUMBER_WORDS.items():
            p = r"\b" + word + r"\b"
            result = re.sub(p, digit, result, flags=re.IGNORECASE)
        return result

    # Whisper sometimes outputs random caps mid-sentence on a tiny set of
    # common function/discourse words. Anything OUTSIDE this set is left
    # alone — that's the only safe way to preserve proper nouns like
    # Mexico, Reggie, Gmail, Uber, Slack, Zillow, etc. The earlier
    # implementation used a deny-list of "words to keep capped" and
    # silently lowercased every other mid-sentence cap, which murdered
    # every proper noun in sight.
    _LOWERCASE_MIDSENTENCE = {
        # Function / discourse words Whisper randomly capitalizes
        "However", "But", "And", "Or", "So", "Then", "Yet", "Plus",
        "Maybe", "Actually", "Basically", "Honestly", "Literally",
        "Like", "Yeah", "Yes", "Okay", "Well", "Just", "Even",
        "Also", "Now", "Here", "There", "Just", "Still", "Already",
        "Anyway", "Instead", "Although", "Though", "Either", "Neither",
        "Sometimes", "Always", "Never", "Often", "Maybe",
    }

    def _fix_mid_sentence_caps(self, text):
        """
        Fix words that Whisper randomly capitalizes mid-sentence — but ONLY
        for a known list of common function/discourse words. Everything else
        is left as Whisper wrote it.

        Example: "and it's working However I think" -> "...working however I think"
        But: "trip to Mexico" stays "trip to Mexico" (Mexico is not in our list).
        """
        def fix_cap(match):
            before = match.group(1)
            word = match.group(2)
            if word in self._LOWERCASE_MIDSENTENCE:
                return before + word[0].lower() + word[1:]
            return before + word  # leave proper nouns alone

        # Match: lowercase letter (or comma) + space(s) + Capitalized word
        return re.sub(
            r'([a-z,]\s+)([A-Z][a-z]+)',
            fix_cap,
            text,
        )

    # Days of the week and months — always capitalized
    _PROPER_WORDS = [
        "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
        "january", "february", "march", "april", "may", "june",
        "july", "august", "september", "october", "november", "december",
    ]

    def _capitalize_proper_words(self, text):
        """Capitalize days of the week, months, and other known proper words."""
        result = text
        for word in self._PROPER_WORDS:
            result = re.sub(
                r'\b' + word + r'\b',
                lambda m: m.group(0).capitalize(),
                result,
                flags=re.IGNORECASE,
            )
        return result

    def _smart_capitalize(self, text):
        """Capitalize after sentence-ending punctuation and at the start."""
        if not text:
            return text
        # Capitalize known proper words (days, months)
        result = self._capitalize_proper_words(text)
        # Capitalize first character — but preserve recognizably mixed-case
        # words like iPhone / eBay / iCloud. Heuristic: if the first letter is
        # lowercase AND the second letter is uppercase, it's a brand-style
        # word and we should leave it alone (otherwise we get "IPhone").
        if len(result) > 1:
            if not (result[0].islower() and result[1].isupper()):
                result = result[0].upper() + result[1:]
        else:
            result = result.upper()
        # Capitalize after sentence-ending punctuation
        result = re.sub(
            r'([.!?]\s+)([a-z])',
            lambda m: m.group(1) + m.group(2).upper(),
            result)
        # Capitalize after newlines
        result = re.sub(
            r'(\n\s*)([a-z])',
            lambda m: m.group(1) + m.group(2).upper(),
            result)
        # Capitalize standalone "I"
        result = re.sub(r'\bi\b', 'I', result)
        return result

    def _ensure_trailing_punctuation(self, text):
        """
        Each dictation (Ctrl+Space release) is a complete thought.
        If the text doesn't already end with sentence-ending punctuation,
        append a period.
        """
        if not text:
            return text
        stripped = text.rstrip()
        if stripped and stripped[-1] not in '.!?':
            return stripped + '.'
        return stripped

    def _clean_whitespace(self, text):
        """Normalize whitespace and fix spacing around punctuation."""
        result = text
        # Remove space before punctuation
        result = re.sub(r'\s+([.,!?;:])', r'\1', result)
        # Ensure space after sentence punctuation — but DON'T split intra-token
        # dots/commas in emails, URLs, decimals, filenames (gmail.com,
        # config.json, 3.5, 1,000). A dot/comma followed by a lowercase letter
        # or digit is an intra-token separator; one followed by a CAPITAL is a
        # sentence break. ! ? ; : always take a following space.
        result = re.sub(r'([.,])([A-Z])', r'\1 \2', result)
        result = re.sub(r'([!?;:])([A-Za-z])', r'\1 \2', result)
        # Collapse multiple spaces (preserve newlines)
        result = re.sub(r'[^\S\n]+', ' ', result)
        # Collapse multiple newlines
        result = re.sub(r'\n{3,}', '\n\n', result)
        # Remove leading/trailing space on each line
        lines = result.split('\n')
        result = '\n'.join(line.strip() for line in lines)
        return result
