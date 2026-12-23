"""Headless smoke test for freefall-companion v2 logic (no Tk, no windows)."""
import importlib.util
import queue
import threading
import time
from collections import deque
from pathlib import Path
from types import SimpleNamespace

PATH = r"C:\Users\Admin\Documents\Default Project\freefall\tools\freefall-companion.py"
spec = importlib.util.spec_from_file_location("ffcomp", PATH)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

args = SimpleNamespace(
    runs="runs", cwd=".", run=None, visible=False, exclude_capture=True,
    no_cursor=False, no_banner=False, selftest=False, selftest_secs=20,
    no_dpi=True, debug=False,
)

# Build the object without __init__ (no Tk), then stub the drawing methods.
c = mod.Companion.__new__(mod.Companion)
c.tk = None
c.args = args
c.runs_dir = Path("nonexistent-runs-dir")
c.q = queue.Queue()
c.tray_q = queue.Queue()
c.tray_evt_q = queue.Queue()
c.stop = threading.Event()
c.proc = None
c._child_origin = ""
c.state = mod.IDLE
c.state_detail = ""
c.state_t = time.monotonic()
c.heard = None
c.task = None
c.provider = ""
c.live = False
c.plan_total = 0
c.plan_done = 0
c.feed = []
c.flash = None
c.wake_until = 0.0
c._return_listen_at = 0.0
c._continuous_hint = False
c.display_w = 0
c.display_h = 0
c.level_db = -120.0
c.level_shown = -120.0
c.level_t = 0.0
c._tray_step = -1
c._tray_step_t = 0.0
c.vx, c.vy, c.vw, c.vh = 0, 0, 2560, 1440
c.sx, c.sy = 0, 0
c.cw, c.ch = 2560, 1440
c.target = None
c.click_pending = None
c.trail = deque(maxlen=16)
c.ripples = []
c.flashes = []
c.last_interrupt_shown = 0.0
c._canvas_drawn = False
c._logs_next = 0.0
c._banner_dirty = True
c._banner_next = 0.0
c._panel_accent = None
c._panel_img = None
c.cur_file = None
c.offset = 0
c._draw_banner = lambda now: None
c._ensure_panel = lambda accent: None

checks = 0


def ok(cond, label):
    global checks
    checks += 1
    if not cond:
        raise AssertionError(f"FAIL: {label}")
    print(f"  ok: {label}")


# 1. session event with STT -> LISTENING
c.handle_event({"type": "session", "provider": "gemini:gemini-3.1-flash-lite",
                "live": True, "config": {"stt": "whisper:small"}})
ok(c.state == mod.LISTENING, "session with stt -> LISTENING")
ok(c.provider == "gemini:gemini-3.1-flash-lite", "provider recorded")
ok(c.live is True, "live recorded")

# 2. turn event carries display size -> THINKING + grid mapping basis
c.handle_event({"type": "turn", "context": "frame #1 (2560x1440 px)"})
ok(c.display_w == 2560 and c.display_h == 1440, "display size parsed from turn")
ok(c.state == mod.THINKING, "turn -> THINKING")

# 3. turn_done -> plan counted
c.handle_event({"type": "turn_done", "text": "click 500 400\ntype hello\n"})
ok(c.plan_total == 2, "plan_total = 2")

# 4. timing click -> ACTING + feed + cursor target on the 0-1000 grid
c.handle_event({"type": "timing", "index": 1, "command": "click 500 400",
                "extra": {"verdict": "allow"}})
ok(c.state == mod.ACTING, "timing -> ACTING")
ok(c.feed == [("click 500 400", "ok")], "feed entry ok")
ok(c.target == (1280.0, 576.0), f"grid 500,400 -> px 1280,576 (got {c.target})")
ok(c.click_pending == (1280.0, 576.0), "click pending set")
ok(c._anim_active(time.monotonic()) is True, "anim active while target set")

# 5. voice_level event -> meter value
c.handle_event({"type": "voice_level", "db": -32.5})
ok(c.level_db == -32.5, "voice_level event sets level_db")
now = time.monotonic()
c.level_t = now
c._ease_level(now)
ok(c.level_shown > -120.0 and c.level_shown < -32.5 + 0.01,
   f"ease moves shown level toward db (got {c.level_shown:.1f})")

# 6. stdout: voice intent + task lines
c.handle_stdout("[  1.234] voice intent: 'open notepad'")
ok(c.heard == "open notepad", "stdout voice intent parsed")
ok(c.state == mod.THINKING, "intent -> THINKING")
c.handle_stdout("[  2.000] task: open notepad and type hello")
ok(c.task == "open notepad and type hello", "stdout task parsed")
# 7. stdout: raw voice final does NOT force THINKING; wake/ignored/listening stay LISTENING
c.set_state(mod.LISTENING, "say “Ultron …”")
c.handle_stdout("[  3.000] voice final: 'some random chatter'")
ok(c.state == mod.LISTENING, "voice final alone stays LISTENING")
c.handle_stdout("[  3.100] ignored: 'some random chatter' — say 'ultron' to give a command")
ok(c.state == mod.LISTENING, "ignored keeps LISTENING")
c.handle_stdout("[  3.200] wake: listening for a command (30s window)")
ok(c.state == mod.LISTENING and c.wake_until > time.monotonic(), "wake opens window")
c.handle_stdout("[  3.300] listening: ready for next command")
ok(c.state == mod.LISTENING, "listening line keeps LISTENING")
# 8. interrupt while LISTENING is ignored (no false pause banner)
c.flash = None
c.handle_event({"type": "interrupt", "reason": "user mouse_move"})
ok(c.flash is None, "mouse_move interrupt ignored while LISTENING")
# 9. frame-pixel coordinate mapping (max_edge=1280, display 2560x1440 -> frame 1280x720)
c.handle_event({"type": "session", "provider": "gemini:gemini-3.1-flash-lite",
                "live": True, "config": {"stt": "gemini:gemini-3.1-flash-lite", "max_edge": 1280}})
c.handle_event({"type": "turn", "context": "frame #1 (2560x1440 px)"})
ok(c.frame_w == 1280 and c.frame_h == 720, f"frame size computed (got {c.frame_w}x{c.frame_h})")
c.handle_event({"type": "timing", "index": 1, "command": "click 640 360",
                "extra": {"verdict": "allow"}})
ok(c.target == (1280.0, 720.0), f"frame 640,360 -> px 1280,720 (got {c.target})")
c.handle_event({"type": "timing", "index": 2, "command": "click 1205 8",
                "extra": {"verdict": "allow"}})
ok(abs(c.target[0] - 2410.0) < 0.1 and abs(c.target[1] - 16.0) < 0.1,
   f"frame 1205,8 -> px 2410,16 (got {c.target})")
c.frame_w = 0
c.frame_h = 0
# 10. live pointer event + timing extra.screen_xy exact sync
c.handle_event({"type": "pointer", "x": 1920.0, "y": 540.0, "click": True, "verb": "el_press"})
ok(c.target == (1920.0, 540.0) and c.click_pending == (1920.0, 540.0) and c.state == mod.ACTING,
   "live pointer event sets exact target + click_pending")
c.target = None
c.click_pending = None
c.handle_event({"type": "timing", "index": 1, "command": "press #2",
                "extra": {"verdict": "allow", "screen_xy": [2479.2, 26.4]}})
ok(c.target == (2479.2, 26.4) and c.click_pending == (2479.2, 26.4),
   "timing extra.screen_xy sets exact target + click_pending")

# 7. stdout voice level line (robustness path)
c.handle_stdout("[  2.100] voice level: -25.0")
ok(c.level_db == -25.0, "stdout voice level parsed")

# 8. inspect -> rectangle flash
c.flashes.clear()
c.handle_event({"type": "timing", "index": 2, "command": "inspect 100 100 200 150",
                "extra": {"verdict": "allow"}})
ok(len(c.flashes) == 1, "inspect flash added")
fl = c.flashes[0]
ok((fl["x1"], fl["y1"]) == (256.0, 144.0), "inspect origin mapped")
ok((fl["x2"], fl["y2"]) == (768.0, 360.0), "inspect extent mapped")

# 9. scroll -> ripple, no click
c.ripples.clear()
c.target = None
c.click_pending = None
c.handle_event({"type": "timing", "index": 3, "command": "scroll 500 500",
                "extra": {"verdict": "allow"}})
ok(len(c.ripples) == 1, "scroll ripple added")
ok(c.click_pending is None, "scroll does not click")

# 10. drag -> jump to start, ripple, target end, pending click at end
c.ripples.clear()
c.handle_event({"type": "timing", "index": 4, "command": "drag 100 100 300 300",
                "extra": {"verdict": "allow"}})
ok((c.cx, c.cy) == (256.0, 144.0), "drag jumps to start")
ok(c.target == (768.0, 432.0), "drag target is end")
ok(len(c.ripples) == 1, "drag start ripple")
ok(c.click_pending == (768.0, 432.0), "drag pending click at end")

# 11. confirm verdict -> feed warn + flash message
c.feed.clear()
c.handle_event({"type": "timing", "index": 5, "command": "type rm -rf x",
                "extra": {"verdict": "confirm"}})
ok(c.feed[-1] == ("type rm -rf x", "warn"), "confirm verdict -> warn feed")
ok(c.flash is not None and "confirmation" in c.flash[0], "confirm flash shown")

# 12. rejected -> bad feed
c.handle_event({"type": "rejected", "raw": "delete everything", "reason": "risky"})
ok(c.feed[-1][1] == "bad", "rejected -> bad feed")

# 13. provider_error -> ERROR
c.handle_event({"type": "provider_error", "error": "ReadTimeout"})
ok(c.state == mod.ERROR, "provider_error -> ERROR")

# 14. run_done -> DONE
c.handle_event({"type": "run_done", "status": "done", "summary": "opened notepad"})
ok(c.state == mod.DONE, "run_done done -> DONE")

# 15. stale level -> meter falls back to idle target
c.level_t = time.monotonic() - 10.0
c.level_shown = -30.0
c._ease_level(time.monotonic())
ok(c.level_shown < -30.0, "stale level eases back toward silence")

# 16. tray level quantization only while LISTENING
c.set_state(mod.LISTENING, "speak a command")
c.level_db = -20.0
c.level_shown = -20.0
c.level_t = time.monotonic()
c._tray_step = -1
c._tray_step_t = 0.0
c._ease_level(time.monotonic())
ok(c._tray_step >= 0, f"listening + level -> tray step set (got {c._tray_step})")
drained = []
while not c.tray_evt_q.empty():
    drained.append(c.tray_evt_q.get_nowait())
ok(any(k == "level" for k, _ in drained), "tray level message posted")
ok(c.tray_q.empty(), "state/level went to tray_evt_q, not tray_q")

print(f"\nPASS — {checks} checks")
