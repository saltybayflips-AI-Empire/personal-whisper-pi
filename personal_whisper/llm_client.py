"""
LLM client + Ollama lifecycle for Personal Whisper.

The AI cleanup pass uses any OpenAI-compatible chat-completions endpoint:

  - Ollama (local)            — http://localhost:11434/v1, free forever
  - Groq (cloud)              — free tier, fast
  - OpenRouter (cloud)        — has free models like gemini-2.0-flash-exp:free
  - Custom OpenAI-compatible  — any base URL + API key

All four expose the same /chat/completions shape, so LLMClient is a thin
HTTP wrapper around requests. Per-provider quirks (e.g. Ollama doesn't
need an API key, OpenRouter wants a Referer) live in PROVIDERS below.

Ollama-specific helpers (`detect_ollama_running`, `ensure_ollama_running`,
`list_ollama_models`) make it so a user who installed Ollama via winget
or the official installer never has to manually start the daemon — we
detect it, and if it's down but installed, we spawn `ollama serve` for
them. If Ollama isn't installed at all, the caller gracefully falls back
to "no AI cleanup" instead of crashing.
"""

from __future__ import annotations

import json
import os
import subprocess
import time
from dataclasses import dataclass
from typing import Optional

import requests


@dataclass(frozen=True)
class ProviderPreset:
    label: str
    base_url: str
    default_model: str
    requires_api_key: bool
    extra_headers: dict[str, str]


# Default Ollama model for dictation cleanup is llama3.2:3b — small enough
# to respond in <2s on most consumer GPUs (and reasonable on CPU too),
# and accurate enough for the simple "fix obvious typos and casing" task
# the cleanup prompt asks for. Bigger models are overkill for this.
PROVIDERS: dict[str, ProviderPreset] = {
    "ollama": ProviderPreset(
        label="Ollama (local — free forever)",
        base_url="http://localhost:11434/v1",
        default_model="llama3.2:3b",
        requires_api_key=False,
        extra_headers={},
    ),
    "groq": ProviderPreset(
        label="Groq (cloud — free tier)",
        base_url="https://api.groq.com/openai/v1",
        default_model="llama-3.1-8b-instant",
        requires_api_key=True,
        extra_headers={},
    ),
    "openrouter": ProviderPreset(
        label="OpenRouter (cloud — has free models)",
        base_url="https://openrouter.ai/api/v1",
        default_model="google/gemini-2.0-flash-exp:free",
        requires_api_key=True,
        extra_headers={
            "HTTP-Referer": "https://github.com/saltybayflips-AI-Empire/personal-whisper",
            "X-Title": "Personal Whisper",
        },
    ),
    "custom": ProviderPreset(
        label="Custom OpenAI-compatible endpoint",
        base_url="",
        default_model="",
        requires_api_key=True,
        extra_headers={},
    ),
}


class LLMClient:
    """One HTTP client that fronts every supported provider."""

    def __init__(
        self,
        provider: str,
        api_key: str = "",
        model: str = "",
        base_url: str = "",
        timeout: float = 4.0,
    ):
        if provider not in PROVIDERS:
            raise ValueError(f"Unknown LLM provider: {provider}")
        preset = PROVIDERS[provider]
        self.provider = provider
        self.api_key = api_key
        self.model = model or preset.default_model
        self.base_url = (base_url or preset.base_url).rstrip("/")
        self.timeout = timeout
        self._extra_headers = dict(preset.extra_headers)
        self._requires_api_key = preset.requires_api_key

    @property
    def configured(self) -> bool:
        """Does the client have everything it needs to make a real call?"""
        if not self.base_url:
            return False
        if self._requires_api_key and not self.api_key:
            return False
        if not self.model:
            return False
        return True

    def chat(
        self,
        system: str,
        user: str,
        max_tokens: int = 400,
        temperature: float = 0.1,
    ) -> Optional[str]:
        """Send one chat-completion. Returns assistant text, or None on any
        failure. Temperature defaults to 0.1 (near-deterministic) because the
        cleanup task should be conservative, not creative."""
        if not self.configured:
            return None
        url = f"{self.base_url}/chat/completions"
        headers = {"Content-Type": "application/json", **self._extra_headers}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = {
            "model": self.model,
            "temperature": temperature,
            "max_tokens": max_tokens,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        try:
            r = requests.post(url, headers=headers, data=json.dumps(payload),
                              timeout=self.timeout)
        except requests.RequestException as e:
            print(f"  [{self.provider}] network error: {e}", flush=True)
            return None
        if r.status_code == 429:
            print(f"  [{self.provider}] rate-limited (429) — skipping cleanup", flush=True)
            return None
        if not r.ok:
            print(f"  [{self.provider}] {r.status_code}: {r.text[:200]}", flush=True)
            return None
        try:
            return r.json()["choices"][0]["message"]["content"].strip()
        except (KeyError, IndexError, json.JSONDecodeError):
            return None


# ─── Ollama lifecycle helpers ──────────────────────────────────────

def detect_ollama_running(timeout: float = 0.6) -> bool:
    """Quick probe to see if Ollama is reachable on its default port.

    Used by the Settings dialog to show a status indicator and by
    ensure_ollama_running() to decide whether we need to spawn it.
    Never raises — returns False on any failure.
    """
    try:
        r = requests.get("http://localhost:11434/api/tags", timeout=timeout)
        return r.ok
    except requests.RequestException:
        return False


def list_ollama_models(timeout: float = 1.5) -> list[str]:
    """Return the list of pulled Ollama models, or [] if Ollama isn't
    reachable. Lets the Settings dialog suggest model names that actually
    exist locally."""
    try:
        r = requests.get("http://localhost:11434/api/tags", timeout=timeout)
        if not r.ok:
            return []
        data = r.json()
        return [m.get("name", "") for m in data.get("models", []) if m.get("name")]
    except (requests.RequestException, ValueError):
        return []


def find_ollama_executable() -> str:
    """Return absolute path to ollama.exe if installed, else empty string."""
    candidates = [
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe"),
        r"C:\Program Files\Ollama\ollama.exe",
        r"C:\Program Files (x86)\Ollama\ollama.exe",
    ]
    for p in candidates:
        if p and os.path.exists(p):
            return p
    # PATH fallback
    for d in os.environ.get("PATH", "").split(os.pathsep):
        p = os.path.join(d, "ollama.exe")
        if os.path.exists(p):
            return p
    return ""


def ensure_ollama_running(wait_seconds: float = 5.0) -> tuple[bool, str]:
    """Best-effort: make sure the Ollama daemon is reachable.

    Returns (ok, message) where ok=True means the daemon is up.
    Message describes the situation in plain English so callers can
    surface it in the UI or log it.

    Behavior:
      1. Already running → True immediately.
      2. Installed but not running → spawn `ollama serve` as a detached
         background process, poll until reachable or timeout.
      3. Not installed → False with a clear message pointing at install steps.

    The spawned daemon survives Personal Whisper exiting — once started,
    it stays available for the next launch (and for the user generally).
    """
    if detect_ollama_running():
        return True, "Ollama daemon is running."

    exe = find_ollama_executable()
    if not exe:
        return False, (
            "Ollama is not installed. Install from https://ollama.com/download "
            "or run `winget install Ollama.Ollama`, then pull a model "
            "with `ollama pull llama3.2:3b`."
        )

    # Spawn `ollama serve` as a detached background process. We pass
    # CREATE_NO_WINDOW so no console flashes for the user, and
    # DETACHED_PROCESS so the daemon survives if Personal Whisper exits.
    try:
        DETACHED_PROCESS = 0x00000008
        CREATE_NO_WINDOW = 0x08000000
        subprocess.Popen(
            [exe, "serve"],
            creationflags=DETACHED_PROCESS | CREATE_NO_WINDOW,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            close_fds=True,
        )
    except Exception as e:
        return False, f"Failed to start Ollama: {e}"

    # Poll until the daemon answers. Cold-start typically takes 1-3 seconds.
    deadline = time.time() + wait_seconds
    while time.time() < deadline:
        if detect_ollama_running():
            return True, "Ollama daemon was not running; started it now."
        time.sleep(0.3)
    return False, (
        f"Started Ollama but it didn't become reachable within "
        f"{wait_seconds:.0f}s. Try opening Ollama from the Start menu manually."
    )
