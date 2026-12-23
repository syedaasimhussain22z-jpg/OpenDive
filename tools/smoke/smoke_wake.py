"""Headless check of the wake-word logic (cli.strip_wake + VoicePipeline gate)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from freefall.cli import _is_noise_transcript, strip_wake
from freefall.audio.voice import VoicePipeline

# strip_wake
cases = [
    ("hey ultron open chrome", True, "open chrome"),
    ("Ultron, open notepad", True, "open notepad"),
    ("ok ultron. what time is it", True, "what time is it"),
    ("hello ultron close the settings app", True, "close the settings app"),
    ("just ultron", True, ""),
    ("hey there ultron, open files", True, "open files"),
    ("hey ultron!", True, ""),
    ("Hey Ultron? open chrome", True, "open chrome"),
    ("ultron!!!", True, ""),
    ("open chrome", False, "open chrome"),
    ("what is the weather", False, "what is the weather"),
    ("ultron ultron open files", True, "ultron open files"),
    ("altron, open telegram", True, "open telegram"),
    ("hey ultra open edge", True, "open edge"),
    ("old tron open notepad", True, "open notepad"),
    ("Hey Electron, open the Telegram app.", True, "open the Telegram app."),
]
for text, want_found, want_rest in cases:
    found, rest = strip_wake(text, "ultron")
    assert (found, rest) == (want_found, want_rest), (text, found, rest)
print("  ok: strip_wake (8 cases)")

# pipeline wake gate
p = VoicePipeline(stt=None, decider=None, wake_words=["ultron"])
assert p.wake_hit("hey ULTRON open chrome")
assert p.wake_hit("ultron")
assert not p.wake_hit("open chrome")
assert not p.wake_hit("goldultron is a word")  # word boundary
p2 = VoicePipeline(stt=None, decider=None)
assert not p2.wake_hit("hey ultron")  # no wake words configured
print("  ok: VoicePipeline.wake_hit")

assert _is_noise_transcript("")
assert _is_noise_transcript("00:00")
assert _is_noise_transcript("00:00:00")
assert _is_noise_transcript("...")
assert not _is_noise_transcript("open chrome")
print("  ok: _is_noise_transcript")
print("PASS - wake word logic")
