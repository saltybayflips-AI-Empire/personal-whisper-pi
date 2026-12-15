#!/usr/bin/env bash
# Personal Whisper — one-shot installer for Raspberry Pi OS (Bookworm, 64-bit)
# and other Debian/Ubuntu desktops.   Run:  bash install_pi.sh
set -euo pipefail
cd "$(dirname "$0")"
DIR="$(pwd)"

echo "== 1/5 System packages (needs sudo) =="
sudo apt-get update -y
sudo apt-get install -y \
  python3 python3-venv python3-pip python3-dev python3-pyqt6 \
  libportaudio2 portaudio19-dev \
  wtype wl-clipboard xdotool xclip \
  git build-essential

echo "== 2/5 Python venv (reuses the system PyQt6) =="
python3 -m venv --system-site-packages venv
./venv/bin/pip install --upgrade pip wheel
./venv/bin/pip install -r requirements-linux.txt

echo "== 3/5 Keyboard access for the hold-to-talk key =="
if id -nG "$USER" | grep -qw input; then
  echo "already in the 'input' group"
else
  sudo groupadd -f input
  sudo usermod -aG input "$USER"
  NEED_RELOGIN=1
fi

echo "== 4/5 Download the speech model now (one time, ~150 MB) =="
MODEL="${PW_MODEL:-base.en}"
./venv/bin/python - "$MODEL" <<'PY'
import sys
from faster_whisper import WhisperModel
m = sys.argv[1]
WhisperModel(m, device="cpu", compute_type="int8")
print("model ready:", m)
PY

echo "== 5/5 Launcher + menu entry =="
chmod +x personal-whisper.sh
mkdir -p ~/.local/share/applications
cat > ~/.local/share/applications/personal-whisper.desktop <<DESK
[Desktop Entry]
Type=Application
Name=Personal Whisper
Comment=Hold Ctrl+Space, talk, release - text appears
Exec="$DIR/personal-whisper.sh"
Icon=audio-input-microphone
Terminal=false
Categories=Utility;Accessibility;
DESK

./venv/bin/python -c "from personal_whisper.linux_desktop import doctor; print('\n'.join(doctor()))"

echo
echo "Installed. Start it from the menu (Accessories > Personal Whisper)"
echo "or run: $DIR/personal-whisper.sh"
if [ "${NEED_RELOGIN:-0}" = 1 ]; then
  echo
  echo ">>> Log out and back in (or reboot) ONCE so the hotkey can see the keyboard."
fi
