"""
Configuration management for Personal Whisper.
Stores user settings in a JSON file in the user's app data directory.
"""

import json
import os
from typing import Any


DEFAULT_CONFIG = {
    "model_size": "base",
    "language": "en",
    "device": "auto",
    "compute_type": "int8",
    "hotkey_modifier": "ctrl",
    "hotkey_key": "space",
    "remove_fillers": True,
    "apply_voice_commands": False,
    "smart_capitalize": True,
    "format_numbers": False,
    "paste_method": "clipboard",  # "clipboard" or "type"
    # Clipboard-only mode: copy the transcribed text to the clipboard but
    # SKIP the Ctrl+V auto-paste (and DON'T restore the previous clipboard
    # contents). Designed for remote-desktop workflows like RustDesk: dictate
    # locally, switch to the remote session, paste manually with Ctrl+V.
    # OFF by default — most users want the existing auto-paste.
    "clipboard_only": False,
    # Streaming chunk-transcription (legacy). OFF: the final pasted text comes
    # from one whole-utterance transcribe on release — cleaner, no chunk-
    # boundary periods. ON restores the old 6s-chunk path (slightly lower
    # post-release wait on long dictations, but choppier output).
    "use_streaming": False,
    "show_floating_indicator": True,
    "start_minimized": False,
    "auto_start_with_windows": False,
    "theme": "dark",

    # ── AI cleanup pass ────────────────────────────────────────────
    # Off by default — existing users aren't surprised by behavior changes.
    # When enabled, after the rule-based formatter runs we send the text to
    # an LLM to fix obvious transcription errors (leading hallucinations,
    # proper-noun casing, brand mishears like "Clark Time" -> "Claude Code").
    # The pass is wrapped in a hard 4s timeout with a graceful fallback to
    # the rule-based output, so dictation cannot break because of an LLM
    # hiccup.
    "ai_cleanup_enabled":   False,
    # Provider: "ollama" / "groq" / "openrouter" / "custom".
    # See personal_whisper/llm_client.py for the preset list.
    "ai_cleanup_provider":  "ollama",
    # Blank → use the provider's default model (e.g. llama3.2:3b for ollama).
    "ai_cleanup_model":     "",
    # Required for groq / openrouter / custom; ignored for ollama.
    "ai_cleanup_api_key":   "",
    # Set ONLY when ai_cleanup_provider is "custom". Otherwise blank uses
    # the provider's preset base URL.
    "ai_cleanup_base_url":  "",
    # Hard timeout per call. Beyond this we keep the rule-based output.
    "ai_cleanup_timeout_sec": 4.0,

    # ── Per-app behaviour profiles ─────────────────────────────────
    # Resolved per dictation from the focused app's exe basename (lowercase)
    # or, for browsers, a site keyword found in the window title. Each value is
    # a dict of overrides; omitted keys fall back to global behaviour, so the
    # defaults below only CHANGE things for the listed apps:
    #   "verbatim": true         -> type exactly what was said: skip filler
    #                               removal, number formatting, auto-capitalise,
    #                               the trailing period, AND the AI cleanup pass
    #                               (terminals / code).
    #   "trailing_period": false -> don't auto-append a sentence period
    #                               (chat apps where a trailing "." reads odd).
    #   "remove_fillers": false  -> keep filler words verbatim.
    "app_profiles": {
        "windowsterminal.exe": {"verbatim": True},
        "cmd.exe":             {"verbatim": True},
        "powershell.exe":      {"verbatim": True},
        "code.exe":            {"trailing_period": False},
        "cursor.exe":          {"trailing_period": False},
        "slack.exe":           {"trailing_period": False},
        "discord.exe":         {"trailing_period": False},
        "slack":               {"trailing_period": False},
        "discord":             {"trailing_period": False},
        # Linux terminals (process names from /proc/<pid>/comm, X11 only)
        "lxterminal":          {"verbatim": True},
        "xterm":               {"verbatim": True},
        "gnome-terminal-":     {"verbatim": True},
        "alacritty":           {"verbatim": True},
        "konsole":             {"verbatim": True},
    },

    # ── Linux only ─────────────────────────────────────────────────
    # "type"  = type the words as keystrokes (default; works in terminals,
    #           leaves your clipboard alone).
    # "paste" = clipboard + Ctrl+V (faster for very long dictations).
    "linux_paste_mode": "type",

    # ── Recovery shortcuts (secondary global hotkeys) ──────────────
    # Esc while recording cancels the current dictation (always on; not listed
    # here). These two combos are global; format "mod+mod+KEY" using
    # ctrl/alt/shift/win + a single letter. Set to "" to disable one. Defaults
    # avoid the Win key (which can pop the Start menu) and are suppressed
    # globally while Personal Whisper runs.
    "shortcut_paste_last": "ctrl+alt+v",   # re-paste the last dictation
    "shortcut_copy_last":  "ctrl+alt+c",   # copy the last dictation to clipboard
}


def get_config_dir() -> str:
    """Get the app config directory, creating it if needed."""
    config_dir = os.path.join(os.path.expanduser("~"), ".personal_whisper")
    os.makedirs(config_dir, exist_ok=True)
    return config_dir


def get_config_path() -> str:
    return os.path.join(get_config_dir(), "config.json")


def _gpu_aware_default_model() -> str:
    """First-run default Whisper model, chosen for the hardware.

    Use the more accurate "medium" model when a CUDA GPU is present AND its
    runtime libraries are installed — benchmarked at ~1.3s for a 17s clip on a
    consumer GPU (~13x real time), so the accuracy is effectively free, and it
    over-segments far less than "small". On CPU-only machines (or a GPU whose
    CUDA libs aren't installed yet) stay on the lighter "base", which is fast
    on CPU. This makes a capable machine "fast AND accurate" out of the box
    without risking slow large-on-CPU transcription.
    """
    import platform as _pf
    import sys as _sys
    if _sys.platform == "darwin":
        # No CUDA on a Mac. Apple Silicon is quick enough for small.en;
        # Intel MacBook Airs (dual-core i5) do base.en in ~4 s per sentence.
        return "small.en" if _pf.machine().lower() == "arm64" else "base.en"
    if _pf.machine().lower() in ("aarch64", "arm64", "armv7l"):
        # Raspberry Pi / ARM: CPU only. base.en is the best speed/accuracy
        # trade on a Pi 5 (~1-2 s for a short sentence). Pi 4: try tiny.en.
        return "base.en"
    try:
        import ctranslate2
        if ctranslate2.get_cuda_device_count() <= 0:
            return "base"
        import importlib.util
        spec = importlib.util.find_spec("nvidia")
        for base in (getattr(spec, "submodule_search_locations", []) or []):
            if os.path.isfile(os.path.join(base, "cublas", "bin", "cublas64_12.dll")):
                return "medium"
    except Exception:
        pass
    return "base"


def load_config() -> dict:
    """Load config from disk, merging with defaults for any missing keys."""
    config = DEFAULT_CONFIG.copy()
    path = get_config_path()
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                saved = json.load(f)
            config.update(saved)
        except (json.JSONDecodeError, IOError):
            pass  # Use defaults if config is corrupted
    else:
        # First run (no config yet): pick a hardware-appropriate default
        # model and persist it, so a GPU machine gets "small" automatically.
        config["model_size"] = _gpu_aware_default_model()
        try:
            save_config(config)
        except OSError:
            pass
    return config


def save_config(config: dict):
    """Save config to disk."""
    path = get_config_path()
    with open(path, "w", encoding="utf-8") as f:
        json.dump(config, f, indent=2, ensure_ascii=False)


def update_config(key: str, value: Any):
    """Update a single config key and save."""
    config = load_config()
    config[key] = value
    save_config(config)
    return config
