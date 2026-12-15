"""
Transcription module using faster-whisper for local speech-to-text.
Downloads and caches the Whisper model on first use.
"""

import os
import sys
import time
import threading
import numpy as np
from typing import Optional, Callable


def _register_cuda_dll_dirs():
    """On Windows, make the pip-installed NVIDIA CUDA libraries findable.

    `pip install nvidia-cublas-cu12 nvidia-cudnn-cu12` drops the DLLs into
    site-packages/nvidia/<lib>/bin, which Windows does NOT search by
    default — so ctranslate2 fails with "Library cublas64_12.dll is not
    found" even though the package is installed. Registering those dirs as
    DLL search locations fixes it. No-op off Windows or if the packages
    aren't installed (then we just run on CPU).
    """
    if sys.platform != "win32":
        return
    try:
        import importlib.util
        spec = importlib.util.find_spec("nvidia")
        locations = list(getattr(spec, "submodule_search_locations", []) or [])
        for base in locations:
            for sub in ("cublas", "cudnn", "cuda_nvrtc"):
                bindir = os.path.join(base, sub, "bin")
                if os.path.isdir(bindir):
                    # add_dll_directory covers DLL *dependency* resolution;
                    # prepending PATH covers ctranslate2's explicit
                    # LoadLibrary("cublas64_12.dll") call (which searches PATH,
                    # not the user-dll-dirs). Belt and suspenders — one alone
                    # wasn't enough on Windows.
                    try:
                        os.add_dll_directory(bindir)
                    except (OSError, AttributeError):
                        pass
                    if bindir not in os.environ.get("PATH", ""):
                        os.environ["PATH"] = bindir + os.pathsep + os.environ.get("PATH", "")
    except Exception:
        pass  # best-effort; CPU still works without the GPU libs


# Register CUDA DLL dirs BEFORE importing faster_whisper (which pulls in
# ctranslate2), so the loader can find the GPU libraries when a CUDA model
# is created.
_register_cuda_dll_dirs()

from faster_whisper import WhisperModel  # noqa: E402


DEFAULT_MODEL_SIZE = "base"
DEFAULT_COMPUTE_TYPE = "int8"


def _log(msg):
    """Print timestamped log to console."""
    print(f"  [Whisper] {msg}", flush=True)


class Transcriber:
    """Wraps faster-whisper for local speech-to-text transcription."""

    # Paths relative to the package directory
    _PKG_DIR = os.path.dirname(__file__)
    _SPEECH_PROFILE_PATH = os.path.join(_PKG_DIR, "speech_profile.txt")
    _CUSTOM_WORDS_PATH = os.path.join(_PKG_DIR, "custom_words.json")

    def __init__(
        self,
        model_size: str = DEFAULT_MODEL_SIZE,
        device: str = "auto",
        compute_type: str = DEFAULT_COMPUTE_TYPE,
        language: str = "en",
    ):
        self.model_size = model_size
        self.device = device
        self.compute_type = compute_type
        self.language = language
        self._model: Optional[WhisperModel] = None
        self._lock = threading.Lock()
        self._model_ready = threading.Event()
        self._loading = False
        # Device the model actually loaded on ("cuda"/"cpu"); set in
        # load_model. Drives the beam-width choice in transcribe().
        self._active_device = "cpu"
        self._initial_prompt = self._load_speech_profile()
        self._hotwords = self._load_hotwords()

    def _load_speech_profile(self) -> str:
        """Load the speech profile text that primes Whisper with the user's vocabulary."""
        try:
            with open(self._SPEECH_PROFILE_PATH, "r", encoding="utf-8") as f:
                text = f.read().strip()
            if text:
                _log(f"Speech profile loaded ({len(text)} chars)")
            return text
        except FileNotFoundError:
            return ""

    def _load_hotwords(self) -> str:
        """Load hotwords from custom_words.json (the replacement values)."""
        try:
            import json
            with open(self._CUSTOM_WORDS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
            words = [v for k, v in data.items() if not k.startswith("_")]
            if words:
                hw = ", ".join(words)
                _log(f"Hotwords loaded: {hw}")
                return hw
            return ""
        except (FileNotFoundError, Exception):
            return ""

    def reload_profile(self):
        """Reload speech profile and hotwords (call after user edits them)."""
        self._initial_prompt = self._load_speech_profile()
        self._hotwords = self._load_hotwords()

    def _get_cache_dir(self) -> str:
        """Return the directory where models are cached."""
        cache = os.path.join(os.path.expanduser("~"), ".personal_whisper", "models")
        os.makedirs(cache, exist_ok=True)
        return cache

    # Model sizes that have a dedicated English-only (".en") build. The .en
    # models are the SAME size/speed as their multilingual counterparts but
    # noticeably more accurate on English — so for English users they're a
    # free win, and they make dropping to a smaller (faster) size far less
    # costly in accuracy. ("large" has no .en variant.)
    _EN_CAPABLE = {"tiny", "base", "small", "medium"}

    def _effective_model_size(self) -> str:
        """Map the configured model to its English-only variant when the
        language is English. e.g. 'base' + en -> 'base.en'. Leaves non-English
        or already-suffixed / non-.en-capable sizes unchanged."""
        size = (self.model_size or "base").strip()
        lang = (self.language or "").lower()
        if (lang in ("en", "english") and size in self._EN_CAPABLE
                and not size.endswith(".en")):
            return size + ".en"
        return size

    def _detect_device(self):
        """Detect whether to use CUDA GPU or CPU. Falls back to CPU safely.

        BUGFIX: the previous check was
            if "cuda" in ctranslate2.get_supported_compute_types("cuda")
        which is ALWAYS False — that function returns compute-TYPE names
        ("float16", "int8", ...), never the string "cuda". So every install
        silently ran Whisper on the CPU even with a working GPU, making
        transcription far slower than it needed to be. The correct probe is
        get_cuda_device_count() > 0.
        """
        if self.device != "auto":
            return self.device, self.compute_type

        try:
            import ctranslate2
            if ctranslate2.get_cuda_device_count() > 0:
                # Prefer float16 on GPU; fall back to int8 variants if a
                # given GPU build doesn't advertise it.
                gpu_types = set(ctranslate2.get_supported_compute_types("cuda"))
                if "float16" in gpu_types:
                    ctype = "float16"
                elif "int8_float16" in gpu_types:
                    ctype = "int8_float16"
                else:
                    ctype = "int8"
                _log(f"CUDA GPU detected - using GPU acceleration ({ctype})")
                return "cuda", ctype
        except Exception as e:
            _log(f"CUDA detection failed ({e}); using CPU")

        _log("Using CPU (no CUDA GPU found - this is normal)")
        return "cpu", "int8"

    def load_model(self, progress_callback: Optional[Callable[[str], None]] = None):
        """
        Load the Whisper model. Downloads on first use (~150MB for base).
        Thread-safe - only one load happens at a time.
        """
        with self._lock:
            if self._model is not None or self._loading:
                return
            self._loading = True

        def _status(msg):
            _log(msg)
            if progress_callback:
                progress_callback(msg)

        try:
            device, compute_type = self._detect_device()
            cache_dir = self._get_cache_dir()
            model_id = self._effective_model_size()
            if model_id != self.model_size:
                _log(f"Using English-only model '{model_id}' "
                     f"(faster + more accurate for English than '{self.model_size}')")

            def _build(dev, ctype):
                return WhisperModel(model_id, device=dev,
                                    compute_type=ctype, download_root=cache_dir)

            # Whisper model *construction* only loads weights — it does NOT
            # run any GPU computation, so a broken/mismatched/underpowered GPU
            # builds fine and only fails on the FIRST real inference. That was
            # the "bunch of spaces" bug: the model loaded on a laptop GPU,
            # every transcription silently failed on the GPU compute, and the
            # streamed chunks came back empty. So we VALIDATE the GPU with a
            # real warm-up inference and fall back to CPU if it fails (or
            # hangs). This warm-up doubles as the latency primer it always was
            # (the first CUDA inference pays a one-time ~8s init cost).
            model = None
            if device == "cuda":
                try:
                    _status(f"Loading '{self.model_size}' model (device=cuda)...")
                    candidate = _build("cuda", compute_type)
                    if self._warmup_ok(candidate, timeout_sec=30.0):
                        model = candidate
                        self._active_device = "cuda"
                        _log("GPU validated - using GPU acceleration")
                    else:
                        _status("GPU did not pass the health check; "
                                "falling back to CPU")
                except Exception as gpu_err:
                    _status(f"GPU unavailable ({gpu_err}); falling back to CPU")

            if model is None:
                _status(f"Loading '{self.model_size}' model (device=cpu)...")
                model = _build("cpu", "int8")
                self._active_device = "cpu"
                # Warm up CPU too (cheap) so the first dictation is snappy.
                self._warmup_ok(model, timeout_sec=60.0)

            self._model = model
            _log(f"Active device: {getattr(self, '_active_device', 'cpu')}, "
                 f"model: {model_id}")
            _status(f"Model '{model_id}' ready!")
            self._model_ready.set()
        except Exception as e:
            _status(f"Error loading model: {e}")
            raise
        finally:
            self._loading = False

    def _warmup_ok(self, model, timeout_sec: float = 30.0) -> bool:
        """Run one real inference on 1s of silence to (a) prime the device and
        (b) prove it actually computes. Returns True on success, False if it
        throws OR hangs past timeout_sec. A hang can't be killed (native CUDA
        code), so we run it on a daemon thread and abandon it on timeout —
        the caller then falls back to CPU."""
        result = {"ok": False}

        def _run():
            try:
                warm = np.zeros(16000, dtype=np.float32)  # 1s of silence
                segs, _ = model.transcribe(warm, language=self.language,
                                           beam_size=1, vad_filter=False)
                list(segs)
                result["ok"] = True
            except Exception as e:
                _log(f"Warm-up inference failed: {e}")

        t = threading.Thread(target=_run, daemon=True)
        t.start()
        t.join(timeout_sec)
        if t.is_alive():
            _log(f"Warm-up timed out after {timeout_sec}s")
            return False
        return result["ok"]

    def transcribe(self, audio: np.ndarray) -> str:
        """
        Transcribe a numpy audio array (float32, 16kHz, mono) to text.
        Returns the transcribed text string.
        """
        if self._model is None:
            if self._loading:
                _log("Model is still loading - waiting...")
                self._model_ready.wait(timeout=120)
            else:
                _log("Model not loaded yet - loading now (this may take a moment)...")
                self.load_model()

        if self._model is None:
            raise RuntimeError("Whisper model failed to load. Check logs for details.")

        if audio.dtype != np.float32:
            audio = audio.astype(np.float32)

        duration = len(audio) / 16000
        _log(f"Transcribing {duration:.1f}s of audio...")
        start_time = time.time()

        try:
            # ── Audio boundary handling ────────────────────────────────
            # Whisper hallucinates or mis-decodes the FIRST word when audio
            # starts directly with a phoneme (no silence lead-in). Two failure
            # modes we've observed in the log:
            #   1. Pure hallucination — "Lihood" / "Picas" invented out of nothing
            #      and glued to the actual first word ("PicasOne thing...").
            #   2. Mis-decoded first phoneme — user said "Let's" / "After",
            #      Whisper heard "I" / "If" because the leading consonant was
            #      clipped or unclean.
            # Both go away when Whisper sees a clean ~150 ms of silence before
            # speech, so it has time to "lock in" before decoding the first
            # token. We used to TRIM the first 300 ms (intending to drop the
            # key-release click), but trimming made the problem worse: now the
            # audio starts mid-word and the model has nothing to warm up on.
            # The VAD filter below already handles silence stripping
            # intelligently — it will drop the click if it's there, and respect
            # the silence pad we add. So: pad, don't trim.
            sample_rate = 16000
            # Bumped from 200ms -> 400ms after seeing first-word mishears
            # ("Starting" -> "Crossing") and stray junk ("arto", "dni")
            # persist in production. The extra lead gives Whisper more
            # context before it commits to the first token. Cost is
            # negligible (4kHz x 0.4s = 1600 extra samples per dictation).
            lead_silence_ms = 400      # silence prefix → reduces first-word errors
            # 150 -> 300ms (7/22/26): with the new release grace-tail the last
            # syllable now ARRIVES in the audio; a trail pad shorter than the
            # VAD's speech_pad_ms (200) risked the decoder shaving it back off.
            trail_silence_ms = 300     # silence suffix → protects the final word
            lead = np.zeros(int(lead_silence_ms / 1000 * sample_rate), dtype=audio.dtype)
            trail = np.zeros(int(trail_silence_ms / 1000 * sample_rate), dtype=audio.dtype)
            audio = np.concatenate([lead, audio, trail])

            # Beam width is the biggest speed lever. A wide beam (8) lowers
            # first-word mishears and is ~free on a GPU — but on CPU it's the
            # main reason transcription drags (each extra beam is more compute
            # per token, and CPU has no parallelism to hide it). So we scale
            # it to the device the model actually loaded on: wide on GPU,
            # greedy (1) on CPU for responsiveness. The 400ms lead-silence pad
            # above already covers most first-word accuracy independently of
            # beam width, so the CPU accuracy cost is small.
            _beam = 8 if getattr(self, "_active_device", "cpu") == "cuda" else 1
            transcribe_kwargs = dict(
                language=self.language,
                beam_size=_beam,
                vad_filter=True,
                vad_parameters=dict(
                    # Raised 300 -> 700ms: 300ms split on normal mid-sentence
                    # breaths, manufacturing periods that fragmented the output.
                    # 700ms only breaks on genuine sentence-final pauses.
                    min_silence_duration_ms=700,
                    speech_pad_ms=200,
                    threshold=0.45,           # higher = stricter speech detection
                    min_speech_duration_ms=100,
                ),
                # Carry context across VAD windows so a natural pause isn't
                # turned into a hard mid-sentence period (the #1 fragmentation
                # cause). Safe now that we transcribe the WHOLE utterance in one
                # pass (not independent 6s chunks); the repetition guards below
                # are the proper defense against the hallucination-cascade this
                # was originally disabled for.
                condition_on_previous_text=True,
                compression_ratio_threshold=2.4,
                log_prob_threshold=-1.0,
                no_repeat_ngram_size=3,
                # Reject segments that are mostly noise
                no_speech_threshold=0.6,
            )
            # Prime Whisper with user's vocabulary and speaking style
            if self._initial_prompt:
                transcribe_kwargs["initial_prompt"] = self._initial_prompt
            # Boost recognition of specific words
            if self._hotwords:
                transcribe_kwargs["hotwords"] = self._hotwords

            segments, info = self._model.transcribe(audio, **transcribe_kwargs)

            # IMPORTANT: segments is a generator - iterating it does the actual work
            text_parts = []
            for segment in segments:
                text = segment.text.strip()
                # Skip hallucinated segments (very low confidence or suspicious patterns)
                if segment.no_speech_prob > 0.7:
                    _log(f"  SKIPPED (no_speech={segment.no_speech_prob:.2f}): {text}")
                    continue
                if self._is_hallucination(text, segment.no_speech_prob):
                    _log(f"  SKIPPED (hallucination): {text}")
                    continue
                _log(f"  Segment [{segment.start:.1f}s -> {segment.end:.1f}s]: {text}")
                text_parts.append(text)

            elapsed = time.time() - start_time
            result = " ".join(text_parts)
            _log(f"Transcription done in {elapsed:.1f}s: \"{result[:80]}{'...' if len(result) > 80 else ''}\"")
            return result

        except Exception as e:
            _log(f"Transcription ERROR: {e}")
            import traceback
            traceback.print_exc()
            raise

    @staticmethod
    def _is_hallucination(text: str, no_speech_prob: float = 1.0) -> bool:
        """
        Detect common Whisper hallucinations — repeated phrases, music lyrics,
        or nonsense that appears when processing background noise.

        no_speech_prob gates the PHRASE-LIST check (7/22/26 boundary audit):
        "Thank you." / "Bye." are classic noise-conjured hallucinations, but
        they're also REAL sentence closers in dictated messages — and the old
        unconditional check silently deleted them from the end of real
        dictations. A hallucinated one comes from a non-speech region (high
        no_speech_prob); a real spoken one decodes with a low probability.
        Structural checks (empty / repeats / non-ASCII) stay unconditional.
        """
        import re
        t = text.strip().lower()
        if not t:
            return True

        # Single word or very short gibberish
        if len(t) <= 2 and not t.isalpha():
            return True

        # Common Whisper hallucinations when hearing music/noise — only
        # trusted as hallucinations when Whisper itself doubted the region
        # was speech. A confidently-decoded "thank you" is the user talking.
        hallucination_phrases = [
            "thank you", "thanks for watching", "subscribe",
            "like and subscribe", "please subscribe",
            "you", "bye", "bye bye", "goodbye",
            "the end", "music", "applause",
            "subtitles by", "translated by", "amara.org",
        ]
        if t in hallucination_phrases and no_speech_prob > 0.5:
            return True

        # Repeated word/phrase pattern (e.g. "the the the" or "na na na")
        words = t.split()
        if len(words) >= 3 and len(set(words)) == 1:
            return True

        # Text is all non-ASCII (foreign script hallucination)
        if not any(c.isascii() and c.isalpha() for c in t):
            return True

        return False

    def transcribe_async(
        self,
        audio: np.ndarray,
        callback: Callable[[str], None],
        error_callback: Optional[Callable[[Exception], None]] = None,
    ):
        """Transcribe in a background thread, calling callback with the result."""

        def _worker():
            try:
                text = self.transcribe(audio)
                callback(text)
            except Exception as e:
                _log(f"Async transcription failed: {e}")
                if error_callback:
                    error_callback(e)

        thread = threading.Thread(target=_worker, daemon=True)
        thread.start()

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    def change_model(self, model_size: str):
        """Switch to a different model size."""
        self._model = None
        self._model_ready.clear()
        self.model_size = model_size
