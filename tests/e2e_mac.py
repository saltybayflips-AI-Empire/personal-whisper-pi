"""End-to-end headless dictation test for macOS: fake mic (plays a WAV) +
synthetic Ctrl+Space hold through the real HotkeyListener callbacks + real
app + real Whisper + real pbcopy; captures what Cmd+V would paste."""
import os, sys, threading, time, wave
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

WAV = sys.argv[1] if len(sys.argv) > 1 else os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "speech_test.wav")
with wave.open(WAV) as w:
    pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
SPEECH_SEC = len(pcm) / 16000

import sounddevice as sd
state = {"talking": False, "pos": 0}
class FakeStream:
    active = True
    def __init__(self, samplerate, channels, dtype, blocksize, callback, **kw):
        self.cb, self.bs = callback, blocksize or 1024
    def start(self):
        def run():
            while True:
                if state["talking"] and state["pos"] < len(pcm):
                    blk = pcm[state["pos"]:state["pos"] + self.bs]
                    state["pos"] += len(blk)
                    blk = np.pad(blk, (0, self.bs - len(blk)))
                else:
                    blk = np.zeros(self.bs, np.float32)
                self.cb(blk.reshape(-1, 1), self.bs, None, None)
                time.sleep(self.bs / 16000)
        threading.Thread(target=run, daemon=True).start()
    def stop(self): pass
    def close(self): pass
sd.InputStream = FakeStream

import personal_whisper.mac_desktop as md
md.request_permissions = lambda: None          # no prompts on an unattended Mac
pasted = []
md.send_paste_keys = lambda: (pasted.append(md.read_clipboard()), True)[1]
_old_clip = md.read_clipboard()

from pynput import keyboard
from personal_whisper.app import PersonalWhisperApp
app = PersonalWhisperApp()

def driver():
    t0 = time.time()
    while not getattr(app.transcriber, "_model", None) and time.time() - t0 < 400:
        time.sleep(2)
    print(f"[E2E] model ready after {time.time()-t0:.0f}s", flush=True)
    time.sleep(2)
    app.hotkey._on_key_press(keyboard.Key.ctrl); app.hotkey._on_key_press(keyboard.Key.space)
    time.sleep(0.3); state["talking"] = True
    time.sleep(SPEECH_SEC + 0.5)
    app.hotkey._on_key_release(keyboard.Key.space); app.hotkey._on_key_release(keyboard.Key.ctrl)
    t1 = time.time()
    while not pasted and time.time() - t1 < 400:
        time.sleep(0.5)
    print(f"[E2E] PASTED: {pasted!r}  ({time.time()-t1:.1f}s after release)", flush=True)
    time.sleep(1.2)
    print(f"[E2E] clipboard restored: {md.read_clipboard() == _old_clip}", flush=True)
    os._exit(0 if pasted else 3)
threading.Thread(target=driver, daemon=True).start()
app.run()
