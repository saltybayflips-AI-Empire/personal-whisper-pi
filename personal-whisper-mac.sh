#!/bin/bash
# Launcher used by "Personal Whisper.app" (and fine to run from Terminal).
# Pulls the latest version first when the folder is a git clone.
cd "$(dirname "$0")"
mkdir -p "$HOME/.personal_whisper"
if [ -d .git ]; then
  perl -e 'alarm 10; exec @ARGV' git pull --ff-only -q >/dev/null 2>&1 || true
fi
exec ./venv/bin/python run.py >>"$HOME/.personal_whisper/launcher.log" 2>&1
