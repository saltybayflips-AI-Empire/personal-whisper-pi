#!/usr/bin/env bash
# Start Personal Whisper on Linux. Pulls the latest version first (quietly;
# offline is fine), logs to ~/.personal_whisper/app.log.
cd "$(dirname "$0")"
git pull --ff-only -q 2>/dev/null || true
mkdir -p ~/.personal_whisper
exec ./venv/bin/python run.py >> ~/.personal_whisper/app.log 2>&1
