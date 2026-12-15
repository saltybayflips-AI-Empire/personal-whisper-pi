# AI hand-off — adapting Personal Whisper to this machine

> **macOS** (added 14 Dec 2026): see README_MAC.md. Mac code lives in
> `personal_whisper/mac_desktop.py` (pbcopy, Cmd+V via pynput, NSWorkspace,
> LaunchAgent, permission checks), a `darwin` block at the bottom of
> `auto_paste.py`, and `darwin_intercept` in `hotkey_listener.py` (swallows
> Ctrl+Space). Installer `install_mac.sh` (uv + Python 3.12, PyQt6 < 6.10
> for Intel macOS 12). Tests: `tests/test_mac.py`, `tests/e2e_mac.py`.

Written for an AI assistant (Claude, ChatGPT, etc.) helping the owner of a
Raspberry Pi get this running. Read this first, then README_PI.md.

## What the app is
Hold-to-talk dictation. Hold hotkey → mic audio is recorded → on release,
faster-whisper transcribes it locally → rule-based formatter cleans it →
optional LLM polish → text is typed into the focused app.
Originally Windows-only (Win32 APIs). The Linux port was added in Dec 2026
**without access to a real Pi** — see "Tested vs not tested".

## Pipeline / files (package `personal_whisper/`)
| file | role | Linux status |
|---|---|---|
| `app.py` | orchestrator (Qt app, tray, wiring) | patched: beep, hotkey pick, PID check, clipboard |
| `audio_capture.py` | persistent `sounddevice` mic stream + 350 ms pre-roll ring + release tail | portable, unchanged |
| `transcriber.py` | faster-whisper; CUDA if present else CPU int8 | portable; Pi = CPU |
| `text_formatter.py`, `ai_cleanup.py`, `llm_client.py` | text cleanup | portable |
| `hotkey_listener.py` | Windows low-level hook (pynput) | used on Linux only as X11 fallback |
| **`linux_hotkeys.py`** | NEW: evdev reader of `/dev/input` → works on Wayland + X11 | needs user in `input` group |
| `auto_paste.py` | Win32 clipboard + Ctrl+V; **Linux block at the bottom** overrides `paste_text`, `get_foreground_context` | |
| **`linux_desktop.py`** | NEW: wtype / ydotool / xdotool / wl-clipboard / xclip wrappers, beep, autostart `.desktop`, `doctor()` | |
| `startup.py` | "start at login" → Linux writes `~/.config/autostart/personal-whisper.desktop` | |
| `config.py` | settings in `~/.personal_whisper/config.json`; ARM default model `base.en`; new `linux_paste_mode` | |
| `gui.py` | PyQt6 floating indicator, settings, history | portable (labels still say "Windows" in places) |

Entry point: `run.py` (the `.bat`/`.pyw`/`install.bat` files are Windows-only).
Linux launcher: `personal-whisper.sh`. Installer: `install_pi.sh`.
Logs: `~/.personal_whisper/app.log`. Dictation history: `~/.personal_whisper/dictation_log.jsonl`.

## Tested vs NOT tested
Tested in an **arm64 Debian Bookworm container (QEMU emulation)**:
- `install_pi.sh` installs cleanly (apt + pip, PyQt6 from apt, ctranslate2 aarch64 wheel)
- every module imports; `tests/test_linux.py` passes (typing/paste command
  routing for Wayland + X11 using fake tools, evdev hotkey state machine incl.
  Esc-cancel and Ctrl+Alt+V, Linux PID check, platform guard)
- real transcription of a spoken test clip with `base.en` int8 on ARM CPU
  (word-perfect)
- **full end-to-end dictation** with a fake keyboard + fake mic
  (`tests/e2e_fake_devices.py`): evdev Ctrl+Space hold → record → Whisper →
  formatter → text handed to the typing step, word-perfect.
  Two real bugs were found and fixed this way (app crashed with no X display).

NOT tested (no real Pi, no display, no mic in the container):
- the Qt window/tray on the Pi desktop (labwc Wayland). Tray icons on labwc
  depend on the panel; if no tray shows, the floating indicator still works.
- real keyboard via evdev, real mic capture, wtype typing into real apps
- speed on real Pi 5 hardware (expect ~1–3 s after release for a sentence)

## Likely tweaks, in order of probability
1. **Floating indicator position/focus on Wayland** — Wayland doesn't let
   apps place themselves; the indicator may appear centered or steal focus.
   If it steals focus, typing lands in the indicator: set
   `show_floating_indicator: false` in config.json.
2. **Qt platform** — if Qt fails to start on Wayland, launch with
   `QT_QPA_PLATFORM=xcb` (XWayland) in `personal-whisper.sh`.
3. **Mic choice** — sounddevice uses the default input. List devices:
   `./venv/bin/python -c "import sounddevice as sd; print(sd.query_devices())"`.
   The stream opens at 16 kHz mono (`audio_capture.py`). Pi OS Bookworm's
   PipeWire resamples for you; if you point it at a raw ALSA `hw:` device
   that only does 44.1/48 kHz, open at the native rate and resample.
4. **Hotkey leaks** — on Linux the held Ctrl+Space still reaches the app
   (no suppression). Switch to an unused key (`hotkey_key: "f9"`), or
   implement grab + uinput re-emit in `linux_hotkeys.py` if needed.
5. **Speed** — `model_size: "tiny.en"`; `transcriber.py` uses beam 1 on CPU.
6. **Focused-app profiles** (verbatim in terminals) only work on X11
   (Wayland hides the focused window). Default `type` mode works in
   terminals anyway.

## Quick diagnostics
```bash
./venv/bin/python -c "from personal_whisper.linux_desktop import doctor; print('\n'.join(doctor()))"
./venv/bin/python tests/test_linux.py
QT_QPA_PLATFORM=offscreen ./venv/bin/python tests/e2e_fake_devices.py
tail -50 ~/.personal_whisper/app.log
./venv/bin/python run.py      # foreground, shows errors
```
