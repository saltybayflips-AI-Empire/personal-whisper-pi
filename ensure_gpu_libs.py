"""
Make Personal Whisper fast on any machine that has a capable NVIDIA GPU —
automatically, with no manual setup — while keeping CPU-only machines lean.

WHY THIS EXISTS:
faster-whisper/ctranslate2 can run the speech model on an NVIDIA GPU, which
is ~6-10x faster than CPU (and lets us run the more accurate "small" model).
But it needs two NVIDIA runtime libraries (cuBLAS + cuDNN) that are NOT in
requirements.txt — they're ~700 MB and would be dead weight on a CPU-only
machine. So instead of shipping them to everyone, this script:

  1. Checks whether a usable NVIDIA GPU is actually present.
  2. If yes AND the libraries aren't already installed, pip-installs them.
  3. If no GPU, does nothing — the app falls back to CPU automatically.

It is idempotent and safe to run on every install / launch: it's an instant
no-op once the libraries are present (or when there's no GPU). Run by
install.bat after the main dependencies, and by the launcher as a self-heal.

The transcriber's _register_cuda_dll_dirs() then makes Windows actually find
these DLLs at runtime, and _detect_device() routes to the GPU.
"""

import importlib.util
import os
import subprocess
import sys


# The two NVIDIA pip packages that supply cuBLAS + cuDNN for CUDA 12 /
# ctranslate2 4.x. cuDNN 9 (the >=9.0 pin) is what ctranslate2 4.5+ expects.
_GPU_PACKAGES = ["nvidia-cublas-cu12", "nvidia-cudnn-cu12>=9.0"]


def has_nvidia_gpu() -> bool:
    """True iff ctranslate2 sees at least one usable CUDA device.

    This is the SAME probe the transcriber uses to decide on the GPU, so the
    two never disagree. It works even before the cuBLAS/cuDNN libs are
    installed (counting devices doesn't load them)."""
    try:
        import ctranslate2
        return ctranslate2.get_cuda_device_count() > 0
    except Exception:
        return False


def cuda_libs_present() -> bool:
    """True iff the cuBLAS DLL is already installed (so we can skip the
    ~700 MB download)."""
    try:
        spec = importlib.util.find_spec("nvidia")
        for base in (getattr(spec, "submodule_search_locations", []) or []):
            if os.path.isfile(os.path.join(base, "cublas", "bin", "cublas64_12.dll")):
                return True
            # Non-Windows naming (future-proofing for a Linux port).
            cublas_bin = os.path.join(base, "cublas", "lib")
            if os.path.isdir(cublas_bin):
                return True
    except Exception:
        pass
    return False


def main() -> int:
    if not has_nvidia_gpu():
        print("[GPU] No NVIDIA GPU detected - running on CPU (this is fine).")
        return 0
    if cuda_libs_present():
        print("[GPU] NVIDIA GPU + acceleration libraries already set up.")
        return 0
    print("[GPU] NVIDIA GPU detected. Installing acceleration libraries "
          "(~700 MB, one time)...")
    result = subprocess.run(
        [sys.executable, "-m", "pip", "install", "--quiet", *_GPU_PACKAGES],
    )
    if result.returncode == 0 and cuda_libs_present():
        print("[GPU] GPU acceleration enabled - dictation will be much faster.")
        return 0
    print("[GPU] Could not install GPU libraries; the app will run on CPU "
          "(still works, just slower).")
    return 0  # never fail the install/launch over this


if __name__ == "__main__":
    sys.exit(main())
