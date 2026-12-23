"""Focused check of the tray click-to-launch methods (stubbed Popen)."""
import importlib.util
import queue
import threading
import time
from pathlib import Path
from types import SimpleNamespace

PATH = r"C:\Users\Admin\Documents\Default Project\freefall\tools\freefall-companion.py"
spec = importlib.util.spec_from_file_location("ffcomp", PATH)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

# --- the tray voice args are the continuous drive-mode session ---
TRAY_ARGS = ["--voice", "--live", "--yes-live", "--continuous", "--wake-word", "auto", "--speak", "--max-turns", "10"]
assert mod.Companion.TRAY_VOICE_ARGS == TRAY_ARGS, mod.Companion.TRAY_VOICE_ARGS
print("  ok: TRAY_VOICE_ARGS = continuous drive-mode session")


class FakeProc:
    def __init__(self, alive=True):
        self._alive = alive
        self.terminated = False
        self.stdout = None  # _spawn_child asserts stdout is not None inside reader only

    def poll(self):
        return None if self._alive else 0

    def terminate(self):
        self.terminated = True


def make_companion():
    c = mod.Companion.__new__(mod.Companion)
    c.args = SimpleNamespace(run=None, cwd=".")
    c.q = queue.Queue()
    c.tray_q = queue.Queue()
    c.tray_evt_q = queue.Queue()
    c.stop = threading.Event()
    c.proc = None
    c._child_origin = ""
    c.last_err = ""
    c._next_signal_check = time.monotonic() + 99  # skip the signal check in _poll
    c.flash = None
    c.state = mod.IDLE
    c.state_detail = ""
    c.state_t = time.monotonic()
    c._tray_step = -1
    c._tray_step_t = 0.0
    c._banner_dirty = False
    return c


# --- start spawns with tray args + origin, but not when one is already live ---
c = make_companion()
spawned = {}
c._spawn_child = lambda run_args=None, origin="run": spawned.update(args=run_args, origin=origin)
c._start_tray_session()
assert spawned == {"args": TRAY_ARGS, "origin": "tray"}, spawned
print("  ok: start (idle) -> spawn continuous session, origin=tray")

# now pretend a session is running
c.proc = FakeProc(alive=True)
c._child_origin = "tray"
spawned.clear()
c._flash_calls = []
c._flash = lambda text, secs=1.6: c._flash_calls.append(text)
c._start_tray_session()
assert not spawned, "should not spawn a second session"
assert any("already running" in t for t in c._flash_calls), c._flash_calls
print("  ok: start (busy) -> refused, no second spawn")

# --- stop terminates a live proc, flashes otherwise ---
c2 = make_companion()
proc = FakeProc(alive=True)
c2.proc = proc
c2._flash_calls = []
c2._flash = lambda text, secs=1.6: c2._flash_calls.append(text)
c2._stop_tray_session()
assert proc.terminated, "live session should be terminated"
print("  ok: stop (live) -> terminate called")

c3 = make_companion()
c3.proc = None
c3._flash_calls = []
c3._flash = lambda text, secs=1.6: c3._flash_calls.append(text)
c3._stop_tray_session()
assert any("no session" in t for t in c3._flash_calls), c3._flash_calls
print("  ok: stop (idle) -> 'no session to stop'")

# --- real _poll: child_done for a tray session keeps the companion alive ---
def poll_companion(origin, code=0, last_err=""):
    c = make_companion()
    c._child_origin = origin
    c.last_err = last_err
    c.proc = FakeProc(alive=False)
    c.runs_dir = Path("nonexistent-runs-dir")
    c.canvas_on = False
    c.banner_on = False
    c.confirm_win = None
    c.confirm_deadline = 0.0
    c._logs_next = time.monotonic() + 99  # skip log tail
    c._poll_logs = lambda: None
    c._close_confirm = lambda: None
    c._flash_calls = []
    c._flash = lambda text, secs=1.6: c._flash_calls.append(text)
    scheduled = []
    c.root = SimpleNamespace(after=lambda ms, fn: scheduled.append((ms, fn)))
    c.q.put(("child_done", code))
    c._poll()
    return c, scheduled


c4, scheduled = poll_companion("tray")
assert not any(ms == 6000 for ms, _ in scheduled), "tray session end must not schedule quit"
assert c4.state == mod.IDLE and c4.proc is None
assert any("voice session ended" in t for t in c4._flash_calls), c4._flash_calls
print("  ok: _poll child_done (tray) -> stays alive, no quit scheduled")

# and a --run session ending still schedules the auto-quit (6 s delay)
c5, scheduled = poll_companion("run")
assert any(ms == 6000 for ms, _ in scheduled), "run session end must schedule quit"
print("  ok: _poll child_done (run) -> quit scheduled (unchanged)")

# --- non-zero exit: the session's own reason is shown, not just the code ---
c6, scheduled6 = poll_companion(
    "tray", code=2, last_err="voice input unavailable: Error querying device -1"
)
assert not any(ms == 6000 for ms, _ in scheduled6), "tray error must not schedule quit"
assert c6.state == mod.ERROR, c6.state
assert any("voice input unavailable" in t for t in c6._flash_calls), c6._flash_calls
print("  ok: child_done (tray, exit 2) -> reason flashed, companion alive")

c7, scheduled7 = poll_companion(
    "run", code=2, last_err="voice input unavailable: no microphone"
)
assert any(ms == 6000 for ms, _ in scheduled7), "run error must schedule quit"
assert any("no microphone" in t for t in c7._flash_calls), c7._flash_calls
print("  ok: child_done (run, exit 2) -> reason flashed, quit scheduled")

# --- shortcut IPC: a signal file asks the live companion to start ---
sig = mod.signal_path()
mod.send_signal({"action": "start-voice", "args": ["run", "--voice", "--live"]})
assert sig.exists(), "send_signal did not write the file"
c8 = make_companion()
spawned8 = {}
c8._spawn_child = lambda run_args=None, origin="run": spawned8.update(args=run_args, origin=origin)
c8._check_signal()
assert not sig.exists(), "signal not consumed"
assert spawned8 == {"args": ["run", "--voice", "--live"], "origin": "tray"}, spawned8
print("  ok: signal file -> session spawned with the sender's args")

# busy guard: no second spawn while a session is live
c9 = make_companion()
c9.proc = FakeProc(alive=True)
c9._flash_calls = []
c9._flash = lambda text, secs=1.6: c9._flash_calls.append(text)
spawned9 = {}
c9._spawn_child = lambda run_args=None, origin="run": spawned9.update(args=run_args)
mod.send_signal({"action": "start-voice", "args": None})
c9._check_signal()
assert not spawned9, "busy companion must not spawn a second session"
assert any("already running" in t for t in c9._flash_calls), c9._flash_calls
assert not sig.exists()
print("  ok: signal while busy -> refused, no second spawn")

# corrupt file: ignored and removed, no crash
sig.parent.mkdir(parents=True, exist_ok=True)
sig.write_text("{not json", encoding="utf-8")
c10 = make_companion()
spawned10 = {}
c10._spawn_child = lambda run_args=None, origin="run": spawned10.update(args=run_args)
c10._check_signal()
assert not spawned10 and not sig.exists()
print("  ok: corrupt signal file -> ignored and removed")

print("\nPASS - tray click-to-launch logic")