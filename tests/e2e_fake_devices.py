"""End-to-end headless dictation test: fake keyboard (evdev-shaped) + fake mic
(plays a WAV) + real app + real Whisper; captures what would be typed."""
import os, sys, threading, time, wave
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

WAV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "speech_test.wav")
with wave.open(WAV) as w:
    pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
SPEECH_SEC = len(pcm) / 16000

# ── fake mic ──
import sounddevice as sd
state = {"talking": False, "pos": 0}
class FakeStream:
    active = True
    def __init__(self, samplerate, channels, dtype, blocksize, callback):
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

# ── fake keyboard ──
from evdev import ecodes
import personal_whisper.linux_hotkeys as lh
r_fd, w_fd = os.pipe()
class Ev:
    def __init__(self, c, v): self.type, self.code, self.value = ecodes.EV_KEY, c, v
class FakeKbd:
    name, fd = "fake-keyboard", r_fd
    def read(self):
        data = os.read(r_fd, 4096).decode().split()
        return [Ev(*map(int, x.split(","))) for x in data]
    def close(self): pass
lh.keyboards = lambda: [FakeKbd()]
def key(c, v): os.write(w_fd, f"{c},{v} ".encode())

# ── capture what gets typed ──
import personal_whisper.linux_desktop as ld
typed = []
ld.type_text = lambda t: (typed.append(t), True)[1]

from personal_whisper.app import PersonalWhisperApp
app = PersonalWhisperApp()

def driver():
    t0 = time.time()
    while not getattr(app.transcriber, "_model", None) and time.time() - t0 < 400:
        time.sleep(2)
    print(f"[E2E] model ready after {time.time()-t0:.0f}s", flush=True)
    time.sleep(2)
    key(ecodes.KEY_LEFTCTRL, 1); key(ecodes.KEY_SPACE, 1)
    time.sleep(0.3); state["talking"] = True
    time.sleep(SPEECH_SEC + 0.5)
    key(ecodes.KEY_SPACE, 0); key(ecodes.KEY_LEFTCTRL, 0)
    t1 = time.time()
    while not typed and time.time() - t1 < 400:
        time.sleep(1)
    print(f"[E2E] TYPED: {typed!r}  ({time.time()-t1:.0f}s after release, emulated)", flush=True)
    os._exit(0 if typed else 3)
threading.Thread(target=driver, daemon=True).start()
app.run()
