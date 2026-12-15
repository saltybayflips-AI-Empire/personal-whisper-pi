#!/usr/bin/env bash
# Personal Whisper — one-shot installer for macOS (Intel or Apple Silicon).
# No admin password, no Homebrew, no Xcode needed.
#
#   Fresh Mac, one line in Terminal:
#     curl -fsSL https://raw.githubusercontent.com/saltybayflips-AI-Empire/personal-whisper-pi/main/install_mac.sh | bash
#   Or from a copy you already have:   bash install_mac.sh
#
# Re-running it is safe — it updates the app in place.
set -euo pipefail

REPO_URL="https://github.com/saltybayflips-AI-Empire/personal-whisper-pi"
APP_NAME="Personal Whisper"
UV="$HOME/.local/bin/uv"

# ── 0. Get the code (when run through curl | bash) ────────────────────
here="$(cd "$(dirname "${BASH_SOURCE[0]:-$0}")" 2>/dev/null && pwd || true)"
if [ -n "$here" ] && [ -f "$here/run.py" ]; then
  DIR="$here"
else
  DIR="${PW_DIR:-$HOME/personal-whisper}"
  echo "== 0/6 Downloading Personal Whisper to $DIR =="
  if [ -d "$DIR/.git" ]; then
    git -C "$DIR" pull --ff-only -q
  elif xcode-select -p >/dev/null 2>&1 && command -v git >/dev/null; then
    git clone -q "$REPO_URL" "$DIR"
  else
    # No developer tools: plain download (re-run this line to update).
    mkdir -p "$DIR"
    curl -fsSL "$REPO_URL/archive/refs/heads/main.tar.gz" | tar xz -C "$DIR" --strip-components 1
  fi
fi
cd "$DIR"
[ "$(uname)" = "Darwin" ] || { echo "This installer is for macOS. On Linux/Pi use install_pi.sh"; exit 1; }

echo "== 1/6 uv (Python manager, installs into your home folder) =="
if [ ! -x "$UV" ]; then
  curl -LsSf https://astral.sh/uv/install.sh | env UV_NO_MODIFY_PATH=1 sh >/dev/null
fi
"$UV" --version

echo "== 2/6 Python 3.12 + app libraries (first time ~3-5 min) =="
[ -x venv/bin/python ] || "$UV" venv -q --python 3.12 venv
"$UV" pip install -q --python venv/bin/python --only-binary PyQt6,PyQt6-Qt6 -r requirements-mac.txt

echo "== 3/6 Download the speech model now (one time) =="
MODEL="${PW_MODEL:-$(venv/bin/python -c 'import sys; sys.path.insert(0,"."); from personal_whisper.config import _gpu_aware_default_model as m; print(m())')}"
venv/bin/python - "$MODEL" <<'PY'
import sys
from faster_whisper import WhisperModel
WhisperModel(sys.argv[1], device="cpu", compute_type="int8")
print("model ready:", sys.argv[1])
PY

echo "== 4/6 Build ~/Applications/$APP_NAME.app =="
chmod +x personal-whisper-mac.sh
APP="$HOME/Applications/$APP_NAME.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
cat > "$APP/Contents/MacOS/PersonalWhisper" <<SH
#!/bin/bash
exec "$DIR/personal-whisper-mac.sh"
SH
chmod +x "$APP/Contents/MacOS/PersonalWhisper"
cat > "$APP/Contents/Info.plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>$APP_NAME</string>
  <key>CFBundleDisplayName</key><string>$APP_NAME</string>
  <key>CFBundleIdentifier</key><string>com.saltybayflips.personalwhisper</string>
  <key>CFBundleExecutable</key><string>PersonalWhisper</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSUIElement</key><true/>
  <key>NSMicrophoneUsageDescription</key><string>Personal Whisper listens only while you hold Ctrl+Space, and turns your speech into text on this Mac.</string>
</dict></plist>
PL
codesign --force --deep -s - "$APP" >/dev/null 2>&1 || true

echo "== 5/6 Start at login =="
venv/bin/python -c 'import sys; sys.path.insert(0,"."); from personal_whisper.mac_desktop import enable_autostart; print("autostart:", enable_autostart())'

echo "== 6/6 Check-up =="
venv/bin/python -c 'import sys; sys.path.insert(0,"."); from personal_whisper.mac_desktop import doctor; print("\n".join(doctor()))'

cat <<MSG

Installed. Next:
  1. Open it now:   open "$APP"
  2. macOS will ask 3 times — click Allow / Open System Settings and switch
     "$APP_NAME" ON under Privacy & Security for:
        Microphone · Input Monitoring · Accessibility
     then quit it from the menu-bar icon and open it again.
  3. Hold Ctrl+Space, talk, let go — the words appear where your cursor is.
MSG
if [ "${PW_NO_OPEN:-0}" != 1 ]; then open "$APP" || true; fi
