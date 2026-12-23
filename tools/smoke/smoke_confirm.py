"""Headless check of the confirm-bridge parsing/routing in freefall-companion."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

PATH = str(Path(__file__).resolve().parents[2] / "tools" / "freefall-companion.py")
spec = importlib.util.spec_from_file_location("ffcomp", PATH)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

# 1) regex matches the real log line (with and without the timestamp prefix)
line1 = "[ 29.360] [confirm] press alt+f4  (quits or closes: f4+option). Run it? [y/N]"
line2 = "[confirm] press return  (the focused element is unknown). Run it? [y/N]"
ts = mod.TS_PREFIX.sub("", line1)
assert mod.CONFIRM_LINE.match(ts), "prefixed line not matched"
assert mod.CONFIRM_LINE.match(line2), "plain line not matched"
q = mod.CONFIRM_LINE.match(ts).group(1)
assert q.startswith("press alt+f4"), q
# a normal line must NOT match
assert not mod.CONFIRM_LINE.match("[  6.781] cmd 2.1  press win")
print("  ok: CONFIRM_LINE parsing")

# 2) handle_stdout routes a confirm line to _ask_confirm
args = SimpleNamespace(runs="runs", cwd=".", run=None, visible=False,
                       exclude_capture=True, no_cursor=False, no_banner=False,
                       selftest=False, selftest_secs=20, no_dpi=True, debug=False)
c = mod.Companion.__new__(mod.Companion)
c.args = args
c.set_state = lambda *a: None
asked = []
c._ask_confirm = lambda text: asked.append(text)
c.handle_stdout(line1)
assert asked == ["press alt+f4  (quits or closes: f4+option). Run it? [y/N]"], asked
# non-confirm lines must not trigger it
c.handle_stdout("[  1.000] task: open notepad")
assert len(asked) == 1
print("  ok: handle_stdout routing")

# 3) _answer_confirm writes to proc stdin and closes the window
class FakeStdin:
    def __init__(self): self.data = ""
    def write(self, s): self.data += s
    def flush(self): pass
class FakeProc:
    def __init__(self): self.stdin = FakeStdin()
c.proc = FakeProc()
c.confirm_win = "WINDOW"
c._close_confirm = lambda: setattr(c, "confirm_win", None)
c._flash = lambda *a: None
c.set_state = lambda *a: None
c._answer_confirm("y\n")
assert c.proc.stdin.data == "y\n", c.proc.stdin.data
assert c.confirm_win is None
c._answer_confirm("n\n")
assert c.proc.stdin.data == "y\nn\n"
print("  ok: _answer_confirm writes stdin")

print("PASS — confirm bridge checks")
