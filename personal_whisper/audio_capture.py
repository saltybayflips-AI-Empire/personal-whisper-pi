"""
Audio capture module for Personal Whisper.

The microphone stream is PERSISTENT (opened once, kept running) instead of
being created on every hotkey press. Why (7/22/26 sentence-boundary audit):

  * Creating an InputStream on key-press costs 100-300ms of Windows device
    init — any speech in that window was simply never recorded. That was the
    root cause of clipped first words and the log's "empty dictation" entries
    (short utterances could END before the device even opened).
  * With the stream always live, audio lands in a small rolling ring buffer
    while idle. start_recording() splices the last ~350ms of that ring in
    front of the utterance (PRE-ROLL), so speech that began a beat before
    the key hit bottom is captured — people talk as they press.
  * stop_recording(tail_ms=300) waits a beat before finalizing (GRACE TAIL),
    so the final syllable — still in the air at key-release — makes it in.
    People release the key on the last word, not after it.

Privacy: nothing outside a dictation is kept — idle audio exists only in the
~1.2s rolling ring in RAM and is continuously overwritten, never written to
disk, never transcribed.
"""

import time
import threading
import collections
import numpy as np
import sounddevice as sd
from typing import Optional, Callable


class AudioCapture:
    """Captures audio from the default microphone via a persistent stream."""

    SAMPLE_RATE = 16000  # Whisper expects 16kHz
    CHANNELS = 1
    DTYPE = "float32"
    BLOCK_SIZE = 1024

    RING_SECONDS = 1.2          # rolling idle buffer (pre-roll source)
    DEFAULT_PREROLL_MS = 350    # how much pre-press audio to keep
    DEFAULT_TAIL_MS = 300       # grace period after key-release

    def __init__(self, preroll_ms: int = DEFAULT_PREROLL_MS):
        self._frames: list[np.ndarray] = []
        self._ring: collections.deque[np.ndarray] = collections.deque()
        self._ring_samples = 0
        self._stream: Optional[sd.InputStream] = None
        self._is_recording = False
        self._lock = threading.Lock()
        self._on_level: Optional[Callable[[float], None]] = None
        self._preroll_samples = max(0, int(preroll_ms / 1000 * self.SAMPLE_RATE))

    def set_level_callback(self, callback: Callable[[float], None]):
        """Set a callback that receives the current audio level (0.0-1.0) during recording."""
        self._on_level = callback

    # ── persistent stream ────────────────────────────────────────────────
    def open(self):
        """Open the persistent mic stream (idempotent, safe to call often).
        While idle, audio cycles through the rolling ring; while recording,
        it accumulates in _frames."""
        if self._stream is not None and getattr(self._stream, "active", False):
            return

        # A dead/stale stream (device unplugged, sleep/wake) gets replaced.
        self._teardown_stream()

        def audio_callback(indata, frames, time_info, status):
            if status:
                print(f"Audio status: {status}")
            block = indata.copy()
            with self._lock:
                if self._is_recording:
                    self._frames.append(block)
                    if self._on_level:
                        level = float(np.abs(block).mean())
                        self._on_level(min(1.0, level * 10))  # Amplify for visibility
                else:
                    self._ring.append(block)
                    self._ring_samples += block.shape[0]
                    max_ring = int(self.RING_SECONDS * self.SAMPLE_RATE)
                    while self._ring_samples > max_ring and len(self._ring) > 1:
                        dropped = self._ring.popleft()
                        self._ring_samples -= dropped.shape[0]

        self._stream = sd.InputStream(
            samplerate=self.SAMPLE_RATE,
            channels=self.CHANNELS,
            dtype=self.DTYPE,
            blocksize=self.BLOCK_SIZE,
            callback=audio_callback,
        )
        self._stream.start()

    def close(self):
        """Release the microphone (app shutdown)."""
        with self._lock:
            self._is_recording = False
        self._teardown_stream()

    def _teardown_stream(self):
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None

    # ── recording ────────────────────────────────────────────────────────
    def start_recording(self):
        """Begin keeping audio. Instant — the stream is already running; we
        just flip the flag and splice in the pre-roll from the idle ring."""
        try:
            self.open()  # no-op when healthy; recovers a dead stream
        except Exception as e:
            print(f"[Audio] Could not open microphone stream: {e}")
            return

        with self._lock:
            if self._is_recording:
                return
            # PRE-ROLL: seed the utterance with the last ~350ms of idle
            # audio so speech that started before the keypress isn't lost.
            preroll: list[np.ndarray] = []
            got = 0
            for block in reversed(self._ring):
                preroll.append(block)
                got += block.shape[0]
                if got >= self._preroll_samples:
                    break
            preroll.reverse()
            if preroll and got > self._preroll_samples:
                excess = got - self._preroll_samples
                preroll[0] = preroll[0][excess:]
            self._frames = preroll
            self._ring.clear()
            self._ring_samples = 0
            self._is_recording = True

    def stop_recording(self, tail_ms: int = DEFAULT_TAIL_MS) -> Optional[np.ndarray]:
        """Stop keeping audio and return the captured utterance.

        Waits tail_ms first (GRACE TAIL) so the final syllable — typically
        still sounding when the key is released — gets captured. Pass
        tail_ms=0 to skip (e.g. Esc-cancel). The stream itself stays open
        for the next dictation."""
        if tail_ms > 0 and self._is_recording:
            time.sleep(tail_ms / 1000.0)

        with self._lock:
            self._is_recording = False
            frames, self._frames = self._frames, []

        if not frames:
            return None
        return np.concatenate(frames, axis=0).flatten()

    @property
    def is_recording(self) -> bool:
        return self._is_recording

    def samples_captured(self) -> int:
        """Number of audio samples (across all blocks) captured so far.
        Used by the streaming transcriber to track progress without
        stopping the recording."""
        with self._lock:
            return sum(f.shape[0] for f in self._frames)

    def audio_since(self, offset_samples: int) -> Optional[np.ndarray]:
        """Snapshot of audio captured since the given sample offset, as a
        contiguous float32 1-D array at SAMPLE_RATE. Does NOT stop or mutate
        the recording — safe to call repeatedly from a worker thread while
        recording continues.

        Returns None if no new audio is available (offset is at or past
        the end of the current buffer).
        """
        with self._lock:
            if not self._frames:
                return None
            # Compute cumulative sample boundaries on a copy of the list
            # — _frames may grow under us if a new block arrives mid-loop.
            frames_snapshot = list(self._frames)
        # Find which frame contains offset_samples
        cum = 0
        collected: list[np.ndarray] = []
        for f in frames_snapshot:
            n = f.shape[0]
            if cum + n <= offset_samples:
                cum += n
                continue
            # This frame straddles the offset (or starts after it)
            start_in_frame = max(0, offset_samples - cum)
            collected.append(f[start_in_frame:])
            cum += n
        if not collected:
            return None
        return np.concatenate(collected, axis=0).flatten()

    @staticmethod
    def list_devices() -> list[dict]:
        """List available audio input devices."""
        devices = sd.query_devices()
        input_devices = []
        for i, dev in enumerate(devices):
            if dev["max_input_channels"] > 0:
                input_devices.append({
                    "index": i,
                    "name": dev["name"],
                    "channels": dev["max_input_channels"],
                    "sample_rate": dev["default_samplerate"],
                })
        return input_devices
