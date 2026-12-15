# Personal Whisper

Hold-to-talk voice dictation for Windows. Press and hold **Ctrl+Space**, talk, release — the transcribed text is pasted into whichever app has focus. Runs entirely on your machine; no audio leaves the computer.

Built on top of [`faster-whisper`](https://github.com/SYSTRAN/faster-whisper) (offline Whisper model) + PyQt6 for the floating indicator and tray icon + `pynput` for the global hotkey.

> **Platform: Windows only.** The auto-paste, startup-registration, and window-context features all use Win32 APIs. macOS and Linux users will see a friendly message with alternatives if they try to launch — see [Not on Windows?](#not-on-windows) below.

## First-time install (Windows)

The whole install is click-driven — no terminal needed.

1. **Get the files.** Open https://github.com/saltybayflips-AI-Empire/personal-whisper. Click **`Code`** → **`Download ZIP`**. Save somewhere you'll remember.
2. **Extract the zip.** Right-click → **Extract All...** → pick a stable folder location (`C:\Users\<you>\Personal Whisper\`). Open the extracted folder.
3. **Double-click `install.bat`.** Windows may show a SmartScreen warning — click **More info** → **Run anyway**. The installer will:
   - Install Git, Python 3.12 via `winget` if missing
   - Convert the folder into a Git clone so updates flow automatically
   - Create a Python virtualenv and install ~1.5 GB of ML packages (`faster-whisper`, `ctranslate2`, `Qt6`, etc.) — **this takes 5–10 minutes the first time**
   - Place a **Personal Whisper** shortcut on your desktop
4. **Optional:** run `python add_to_startup.py` once to make Personal Whisper launch automatically when you log in to Windows.

## Daily use

Double-click the **Personal Whisper** desktop icon. The launcher first runs `git pull` to grab any updates, then starts the app silently in your system tray. The first launch downloads the Whisper `base` model (~150 MB).

- **Hold Ctrl+Space, talk, release.** The transcribed + cleaned text gets pasted into the focused app.
- A small floating indicator (bottom-right by default) shows recording / processing / idle state.
- Right-click the system-tray icon for **Settings**, **Transcription History**, **Toggle Indicator**, **Quit**.

## Updating

Updates happen automatically. Every time you double-click the **Personal Whisper** icon, the launcher does `git pull` before starting the app, so the latest fixes are what runs. If `requirements.txt` changes in an update, run `install.bat` again to pick up new Python packages.

## Customising the formatter

Open `personal_whisper/custom_words.json` and add `"heard word": "correct word"` pairs:

```jsonc
{
    "_instructions": "...",
    "clawed": "Claude",
    "picas":  ""
}
```

- Non-empty value → replace heard text with correct text.
- Empty value → strip the word entirely (good for hallucinations Whisper invents).
- Case-insensitive at word boundaries; empty-value entries also catch glued-CamelCase like `PicasOkay`.

The formatter reloads `custom_words.json` on every dictation, so changes take effect immediately — no restart needed.

## Improving accuracy over time

Personal Whisper writes a per-dictation audit log to `~/.personal_whisper/dictation_log.jsonl` (one JSON object per line, raw + formatted text + flags). Use it two ways:

1. Run `python coach.py` to get an automated **`coach_report.md`** with concrete suggestions for `custom_words.json`.
2. Open this folder in Claude Code and ask it to review the log for deeper fixes.

See **[COACH.md](COACH.md)** for full details.

## Query your dictation history from Claude (MCP server)

Personal Whisper ships a tiny **MCP server** (`personal_whisper/mcp_server.py`) that exposes your dictation history to Claude Code, Claude Desktop, or any MCP-aware client. After registering it once you can ask Claude things like *"what did I dictate this morning?"*, *"search my dictations for any time I mentioned Reggie"*, or *"how much have I dictated this week, broken down by app?"*. Everything stays local — the server reads `~/.personal_whisper/dictation_log.jsonl` directly with no network calls.

**Register with Claude Desktop / Claude Code** by adding this to your MCP config (`%APPDATA%\Claude\claude_desktop_config.json` on Windows for Claude Desktop):

```json
{
  "mcpServers": {
    "personal-whisper": {
      "command": "python",
      "args": [
        "C:\\Users\\<you>\\Personal Whisper\\personal_whisper\\mcp_server.py"
      ]
    }
  }
}
```

The server exposes four tools:

- `search_dictations` — filter by text substring, date range, or app context
- `get_dictation` — full record for a specific dictation
- `recent_dictations` — the last N dictations
- `dictation_stats` — totals over a window, with top-apps breakdown

Zero third-party dependencies — runs on any Python ≥ 3.10 already on PATH.

## Files

- `Start Personal Whisper.bat` — desktop launcher (auto-updates then runs the app)
- `Start Personal Whisper.pyw` — entry point (called by the .bat)
- `personal_whisper/` — the Python package (transcriber, formatter, GUI, hotkey listener, audit log)
- `venv/` — local virtualenv (gitignored — each install creates its own)
- `add_to_startup.py` — registers the launcher in Windows Startup
- `build.py` — optional PyInstaller build (only needed if you want a standalone .exe; we recommend the .pyw + venv path instead)
- `coach.py` + `COACH.md` — improvement workflow

## Troubleshooting

- **No dictation hotkey response** — check that another app isn't holding `Ctrl+Space`. Restart Personal Whisper from the desktop icon.
- **First launch is hung on "Loading model"** — first run downloads the Whisper model (~150 MB). Wait 30–60 s; it caches after that.
- **Mic not picking up** — Settings → Privacy & security → Microphone → ensure "Let desktop apps access your microphone" is on.
- **Transcriptions are wrong** — see **[COACH.md](COACH.md)**, or paste a few entries from `~/.personal_whisper/dictation_log.jsonl` into a Claude chat for review.

## Not on Windows?

Personal Whisper doesn't run on macOS or Linux yet. If you try to launch it on either, a guard in `personal_whisper/platform_guard.py` exits cleanly with a printed-and-popup message instead of crashing partway through imports.

**macOS users — use Apple's built-in dictation.** It's already installed.
1. **System Settings → Keyboard → Dictation → toggle On.** First-time setup downloads an offline language model (a few minutes). After that it works fully offline on Apple Silicon Macs.
2. **Press Fn twice** in any text field to start dictating. Press Fn again to stop. The shortcut is customisable in the same Dictation settings.
3. Say "period", "comma", "new line", "question mark", etc. for punctuation. Newer macOS versions also auto-punctuate from natural speech.
4. For shorthand (e.g. `addr` → full address): **System Settings → Keyboard → Text Replacements**.

If Apple Dictation isn't enough and you want streaming + AI cleanup + a custom dictionary (closer to Personal Whisper), look at [Wispr Flow](https://wisprflow.ai) free tier or [MacWhisper](https://goodsnooze.gumroad.com/l/macwhisper).

**Linux users** — see [`nerd-dictation`](https://github.com/ideasman42/nerd-dictation) (local Vosk + xdotool, hold-to-talk) or [`whisper.cpp`](https://github.com/ggerganov/whisper.cpp) (Whisper running locally, CLI-driven).

A native port of Personal Whisper to macOS / Linux is technically straightforward (~4-6 hours of work — most of the codebase is already cross-platform; only `auto_paste.py`, `startup.py`, and the launcher scripts are Windows-specific). If you actually want it, open an issue or ping Khalil.
