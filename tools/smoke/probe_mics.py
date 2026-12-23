"""Probe every audio input: can it be opened, and is there signal?"""
import numpy as np
import sounddevice as sd


def probe(dev, label):
    try:
        with sd.RawInputStream(device=dev, samplerate=16000, channels=1,
                               dtype="int16", blocksize=1600) as s:
            data, overflowed = s.read(4800)  # 0.3 s
        pcm = np.frombuffer(bytes(data), dtype=np.int16).astype(np.float32) / 32768.0
        rms = float(np.sqrt(np.mean(pcm ** 2))) if len(pcm) else 0.0
        peak = float(np.max(np.abs(pcm))) if len(pcm) else 0.0
        print(f"{label}: OPEN ok  rms={rms:.4f} peak={peak:.3f} overflowed={overflowed}")
    except Exception as e:
        print(f"{label}: FAIL {type(e).__name__}: {e}")


probe(None, "default input (None)      ")
probe(5, "[5] Stereo Mix (Realtek WDM)  ")
probe(6, "[6] Line In (Realtek WDM)     ")
probe(7, "[7] Microphone (Realtek WDM)  ")
