# Personal Whisper on a Mac

Hold **Ctrl+Space**, talk, let go — your words are typed where your cursor is.
Speech is turned into text **on the Mac itself** (nothing is uploaded).

Works on Intel and Apple Silicon Macs, macOS 12 or newer.
No admin password, Homebrew or Xcode needed.

## Install (one line in Terminal)
```
curl -fsSL https://raw.githubusercontent.com/saltybayflips-AI-Empire/personal-whisper-pi/main/install_mac.sh | bash
```
(If the repository is private for you: `git clone` it, then `bash install_mac.sh`.)

It puts **Personal Whisper** in your home folder's *Applications*, starts it at
login, and opens it.

## First launch — 3 permissions (one time)
macOS will ask. Turn **Personal Whisper** ON in
*System Settings → Privacy & Security* for:
1. **Microphone** — to hear you
2. **Input Monitoring** — to notice Ctrl+Space from any app
3. **Accessibility** — to press Cmd+V for you

Then quit it from the menu-bar icon and open it again.

## Good to know
- Intel MacBook Air: about 3–4 seconds after you let go for a sentence
  (`base.en` model). Apple Silicon uses the more accurate `small.en`.
- If Ctrl+Space switches your keyboard language instead, turn off
  *System Settings → Keyboard → Keyboard Shortcuts → Input Sources*.
- If nothing is pasted, the text is still on the clipboard — press Cmd+V,
  then check the Accessibility permission.
- Logs: `~/.personal_whisper/app.log` and `launcher.log`.
- Update: it updates itself on launch when installed with git; otherwise
  re-run the install line.
- Self-check: `~/personal-whisper/venv/bin/python -c "from personal_whisper.mac_desktop import doctor; print('\n'.join(doctor()))"`

## Tested
On a real Intel MacBook Air (macOS 12.7.6): installer, 9 unit checks and a
full dictation run (speech in → typed text out, word-perfect, ~4 s).
Not yet tested by a person at the keyboard: the permission prompts and a live
Ctrl+Space in a real app.
