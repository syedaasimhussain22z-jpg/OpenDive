"""Normalize SAPI WAVs to 16 kHz mono PCM16 and build the window-test composite."""
import sys
from pathlib import Path

sys.path.insert(0, r"C:\Users\Admin\Documents\Default Project\freefall\src")
from freefall.audio.sources import read_wav, resample, write_wav

D = str(Path(__file__).resolve().parent)  # w*.wav live next to this script

for name in ("w1", "w2", "w3", "w4"):
    pcm, rate = read_wav(f"{D}\\{name}.wav")
    print(f"{name}: {rate} Hz, {len(pcm) // 2} samples")
    write_wav(f"{D}\\{name}16k.wav", resample(pcm, rate, 16000), 16000)

# window test: "hey ultron" + 2 s silence + "open chrome"
wake, _ = read_wav(f"{D}\\w216k.wav")
cmd, _ = read_wav(f"{D}\\w316k.wav")
silence = b"\x00\x00" * 16000 * 2
write_wav(f"{D}\\window.wav", wake + silence + cmd, 16000)
print("window.wav built:", (len(wake) + len(silence) + len(cmd)) // 2, "samples")
print("PASS - wav prep")