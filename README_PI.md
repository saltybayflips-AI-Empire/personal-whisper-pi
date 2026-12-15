# Personal Whisper — Raspberry Pi / Linux

Hold **Ctrl+Space**, talk, let go — your words are typed into whatever app
you're in. Speech recognition runs **100% on the Pi** (faster-whisper); no
audio leaves the machine. Free, no word limits.

## Install (Raspberry Pi 5, Pi OS Bookworm 64-bit)

```bash
git clone <this repo's URL> ~/personal-whisper
cd ~/personal-whisper
bash install_pi.sh
```

Then **log out and back in once** (so the hotkey can read the keyboard),
and start it from the menu: **Accessories → Personal Whisper**.
A small floating indicator and a tray icon appear. Hold Ctrl+Space and talk.

Needs: a USB mic or headset, ~1 GB free disk, 64-bit Pi OS.
Pi 5 recommended. On a Pi 4 set the model to `tiny.en` (see below).

## Settings — `~/.personal_whisper/config.json`

| setting | what it does |
|---|---|
| `model_size` | `base.en` (default on Pi), `tiny.en` = faster, `small.en` = more accurate but slower |
| `hotkey_modifier` / `hotkey_key` | default `ctrl` + `space`; e.g. `ctrl` + `f9` |
| `linux_paste_mode` | `type` (default, works everywhere incl. terminals) or `paste` (clipboard + Ctrl+V) |
| `ai_cleanup_enabled` | optional text polish by an LLM (Groq free key, or local Ollama). Off by default |

Your own vocabulary: edit `personal_whisper/speech_profile.txt` (who you are,
names you say) and `personal_whisper/custom_words.json` ("heard": "correct").

## If something doesn't work

Run the checklist: `./venv/bin/python -c "from personal_whisper.linux_desktop import doctor; print('\n'.join(doctor()))"`

- **Hotkey does nothing** → `evdev: 0/N readable` means you haven't logged
  out/in since install (or run `sudo usermod -aG input $USER`).
- **Nothing gets typed** → Wayland needs `wtype`, X11 needs `xdotool`
  (`sudo apt install wtype xdotool`). The log says which one failed:
  `~/.personal_whisper/app.log`.
- **No audio / empty text** → check the mic: `arecord -l`, and pick it as the
  default input in the Pi's sound settings.
- **Slow** → `tiny.en` model.

See **AI_HANDOFF.md** if you want an AI assistant to adapt it further.
