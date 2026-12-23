#!/usr/bin/env python3
"""
Freefall companion v2 — tray icon + click-through overlay + live mic meter.

Shows, live, while freefall works:
  * tray icon   : idle / listening / thinking / acting / done / error; while
                  listening the icon brightens with the microphone level
  * banner      : what was heard, the task, a segmented mic-level meter, and
                  a feed of the agent's commands with their safety verdicts
  * cursor      : the agent's pointer easing to each click, a ripple on
                  click, a rectangle flash on inspect, a fading trail

Freeze-safe by construction (v1 once blacked the desktop):
  * every window is styled click-through while still unmapped, then shown,
    and refreshed with SetWindowPos(SWP_FRAMECHANGED) so DWM composites the
    color key correctly before the first paint
  * the render loop is adaptive: the 20 Hz canvas only redraws while
    something animates, the banner only on change or at 8 Hz while a state
    is alive — no constant GDI churn over a 1440p surface
  * all overlay coordinates are window-relative (v1 mixed absolute and
    window-relative coords; harmless on one monitor at 0,0, wrong elsewhere)
  * --selftest shows a small test window first, never the fullscreen one

It never steals focus and never blocks clicks (WS_EX_TRANSPARENT /
WS_EX_NOACTIVATE), and it marks itself WDA_EXCLUDEFROMCAPTURE so capture
APIs (DXGI, Windows.Graphics.Capture, and usually GDI) cannot see it.
--visible turns the exclusion off (the overlay shows up in recordings).

Data sources (both run together):
  1. tail of runs/*.jsonl  — structured events: session, turn, turn_done,
     timing (per command + verdict), voice_level (mic dBFS, emitted by the
     voice pipeline), asked, rejected, run_done, provider_error, interrupt.
  2. in --run mode only, the child session's stdout — voice intent/final,
     task text, result line (the JSONL log does not carry voice events).

Usage:
  python freefall-companion.py                          # watch mode
  python freefall-companion.py --run -- run --voice --live
        (spawns: <this python> -m freefall.cli run --voice --live)
  python freefall-companion.py --selftest               # small test window
  options: --runs DIR  --cwd DIR  --visible  --no-cursor  --no-banner
           --selftest-secs N  --no-dpi  --debug

Tray menu: "Start voice session" launches a continuous voice session
(--voice --live --yes-live --continuous) without a restart; "Stop session"
ends it. Quitting the companion ends whatever session it spawned. A second
launch carrying --run (the desktop icon) asks the live companion to start
the session instead of failing on the single-instance mutex.
"""

from __future__ import annotations

import argparse
import ctypes
import io
import json
import queue
import re
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path

# ---------------------------------------------------------------- win32 ---

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

GWL_EXSTYLE = -20
WS_EX_LAYERED = 0x00080000
WS_EX_TRANSPARENT = 0x00000020
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_NOACTIVATE = 0x08000000
WDA_EXCLUDEFROMCAPTURE = 0x11

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79

# Pixels of this near-black color are see-through in every overlay window.
TRANSPARENT_KEY = "#010203"


def _dpi_aware() -> None:
    try:
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            pass


def virtual_screen() -> tuple[int, int, int, int]:
    return (
        user32.GetSystemMetrics(SM_XVIRTUALSCREEN),
        user32.GetSystemMetrics(SM_YVIRTUALSCREEN),
        user32.GetSystemMetrics(SM_CXVIRTUALSCREEN),
        user32.GetSystemMetrics(SM_CYVIRTUALSCREEN),
    )


user32.GetWindowLongPtrW.restype = ctypes.c_longlong
user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
user32.SetWindowLongPtrW.restype = ctypes.c_longlong
user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_longlong]
user32.SetWindowDisplayAffinity.argtypes = [ctypes.c_void_p, ctypes.c_uint]
user32.SetWindowPos.restype = ctypes.c_bool
user32.SetWindowPos.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int, ctypes.c_int,
    ctypes.c_int, ctypes.c_int, ctypes.c_uint,
]
user32.GetAncestor.restype = ctypes.c_void_p
user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
GA_ROOT = 2


class _POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


user32.GetCursorPos.restype = ctypes.c_bool
user32.GetCursorPos.argtypes = [ctypes.POINTER(_POINT)]


def get_cursor_pos() -> tuple[float, float] | None:
    pt = _POINT()
    if user32.GetCursorPos(ctypes.byref(pt)):
        return float(pt.x), float(pt.y)
    return None


def root_hwnd(win) -> int:
    """Return the true Win32 top-level window HWND (Tkinter's winfo_id() can
    return an inner child frame for overrideredirect Toplevels, so SetWindowPos
    HWND_TOPMOST on winfo_id() alone fails to set WS_EX_TOPMOST on the frame)."""
    h = win.winfo_id()
    r = user32.GetAncestor(h, GA_ROOT)
    return int(r) if r else int(h)


def style_click_through(win, exclude_capture: bool = True) -> None:
    """Make a tkinter window click-through, non-activating and off the
    taskbar — and (optionally) invisible to screen capture.

    IMPORTANT: we deliberately do NOT set WS_EX_LAYERED here. Tk's
    ``-transparentcolor`` owns the layered state and installs the colour-key
    (SetLayeredWindowAttributes) when the window is mapped. If we set
    WS_EX_LAYERED ourselves before mapping, Tk sees the window as already
    layered, skips its colour-key step, and the window renders as NOTHING
    (a layered window with no colour-key/alpha is invisible). This was the
    "mapped but invisible" bug. We only add the flags that don't touch
    layering: click-through, tool-window (no taskbar) and no-activate.

    Call while the window is still unmapped; the SetWindowPos refresh makes
    DWM pick the styles up before the first paint."""
    hwnd = root_hwnd(win)
    style = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
    style |= WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE
    user32.SetWindowLongPtrW(hwnd, GWL_EXSTYLE, style)
    if exclude_capture:
        user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE)
    user32.SetWindowPos(
        hwnd, None, 0, 0, 0, 0,
        SWP_NOMOVE | SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED,
    )


def single_instance() -> bool:
    """True if this is the first companion instance."""
    global _MUTEX  # noqa: PLW0603 - keep the handle alive
    _MUTEX = kernel32.CreateMutexW(None, False, "Local\\FreefallCompanion")
    return kernel32.GetLastError() != 183


_MUTEX = None

# Shortcut IPC: a second launch (desktop icon, freefall-voice.cmd) that loses
# the mutex writes a signal file instead of dying, and the live companion
# picks it up and starts the session. One click always works.
def signal_path() -> Path:
    return Path.home() / ".config" / "freefall" / "tray-signal.json"


def send_signal(payload: dict) -> None:
    p = signal_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload), encoding="utf-8")
    tmp.replace(p)


def read_signal() -> dict | None:
    """Consume a pending signal, if any. A corrupt file is removed, not looped."""
    p = signal_path()
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    try:
        p.unlink(missing_ok=True)
    except OSError:
        pass
    return payload if isinstance(payload, dict) else None

# ---------------------------------------------------------------- state ---

IDLE, LISTENING, THINKING, ACTING, QUESTION, DONE, ERROR = range(7)

# Freefall macOS design tokens (from app/Sources/FreefallClient/UI/Theme.swift)
CANOPY = (255, 114, 70)        # #FF7246 primary orange
CANOPY_HI = (255, 156, 115)    # #FF9C73 highlight
CANOPY_DEEP = (240, 88, 43)    # #F0582B deep
SKY = (126, 175, 255)          # #7EAFFF thinking / inspect
HOLD = (255, 187, 46)          # #FFBB2E waiting / confirm
LANDED = (56, 201, 139)        # #38C98B done
CUTAWAY = (255, 85, 119)       # #FF5577 error
INK_MUTED = (140, 147, 162)    # #8C93A2 idle

STATE_COLORS = {
    IDLE: INK_MUTED,
    LISTENING: CANOPY,
    THINKING: SKY,
    ACTING: CANOPY,
    QUESTION: HOLD,
    DONE: LANDED,
    ERROR: CUTAWAY,
}
STATE_LABEL = {
    IDLE: "Idle",
    LISTENING: "Listening",
    THINKING: "Thinking",
    ACTING: "Acting",
    QUESTION: "Needs input",
    DONE: "Done",
    ERROR: "Error",
}
# States whose banner is alive enough to redraw on a timer (pulse, elapsed).
ALIVE_STATES = (LISTENING, THINKING, ACTING, QUESTION)

# stdout lines carry a "[ 12.345] " prefix; strip it before matching.
TS_PREFIX = re.compile(r"^\[\s*[\d.]+\]\s*")
VOICE_INTENT = re.compile(r"^voice (?:intent|final): '(.*)'\s*$")
TURN_FRAME_RE = re.compile(r"^turn \d+: frame #\d+.*?,\s*(\d+)x(\d+),")
WAKE_LINE = re.compile(r"^wake: listening for a command \((\d+)s window\)\s*$")
IGNORED_LINE = re.compile(r"^ignored:\s*(?:'(.*)'\s*—\s*)?(.*)$")
LISTENING_LINE = re.compile(r"^listening:\s*(.*)$")
RESULT_LINE = re.compile(r"^result: (\w+)(?:\s+after.*)?\s*$")
PROV_ERR = re.compile(r"^provider error: (.*)$")
VOICE_LEVEL_OUT = re.compile(r"^voice level: (-?\d+(?:\.\d+)?)")
# "[confirm] press alt+f4  (quits or closes: f4+option). Run it? [y/N]" —
# the gate's terminal question. In --run mode the child's stdin is a pipe we
# control, so the companion shows the question in a small focusable window
# and answers it with the y/n keys instead of the terminal.
CONFIRM_LINE = re.compile(r"^\[confirm\]\s+(.*)$")
CONFIRM_TIMEOUT_S = 60.0  # no answer in time -> "n" (the safe default)
# Fatal voice-session failures: the session prints one of these and exits
# non-zero (no microphone, bad STT config). Surface the reason in the banner
# instead of a bare exit code.
VOICE_FATAL = re.compile(
    r"^(?:voice input unavailable|voice input stopped|voice decision failed"
    r"|speech-to-text failed|no key for speech)"
)
# Pointer verbs on the 0-1000 grid: move/click/double/drag/scroll/inspect.
CLICK_RE = re.compile(r"^(?:move|click|double|right[-_ ]?click|hover)\s+(-?\d+)\s+(-?\d+)")
DRAG_RE = re.compile(r"^drag\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)")
SCROLL_RE = re.compile(r"^scroll\s+(-?\d+)\s+(-?\d+)")
INSPECT_RE = re.compile(r"^inspect\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)\s+(-?\d+)")
POINT_RE = re.compile(r"^point\s+(-?\d+)\s+(-?\d+)")

TRAIL_S = 1.4  # a trail point lives this long
RIPPLE_S = 0.6
FLASH_S = 0.9

# Mic meter: dBFS range mapped onto the segments.
METER_MIN_DB, METER_MAX_DB, METER_SEGS = -60.0, -6.0, 22
LEVEL_FRESH_S = 2.5  # older than this and the meter reads "idle"


def rgb(t: tuple[int, int, int]) -> str:
    return "#%02x%02x%02x" % t


def lerp_color(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> str:
    t = max(0.0, min(1.0, t))
    return "#%02x%02x%02x" % tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))


# ---------------------------------------------------------------- tray ----

def _render_drop_rgba(size: int, hi_rgb: tuple[int, int, int], mid_rgb: tuple[int, int, int],
                      deep_rgb: tuple[int, int, int], glyph: str = "", bright: float = 1.0) -> "object":
    """Render Freefall's iconic macOS DropShape (circle + tangent tip at top-left)
    with a vertical gradient, specular sheen, crisp white stroke, and optional glyph."""
    import math
    from PIL import Image, ImageDraw

    ss = 4  # 4x supersampling for silky anti-aliased edges
    S = size * ss
    k = S / 28.0
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))

    # Build DropShape polygon in 28x28 coordinates matching BuddyViews.swift
    cx, cy, r = 16.0, 16.0, 9.0
    a0 = math.atan2(7.34 - cy, 18.43 - cx)
    a1 = math.atan2(18.43 - cy, 7.34 - cx)
    if a1 < a0:
        a1 += 2 * math.pi
    pts = [(3.0 * k, 3.0 * k)]
    steps = 40
    for i in range(steps + 1):
        a = a0 + (a1 - a0) * i / steps
        pts.append(((cx + r * math.cos(a)) * k, (cy + r * math.sin(a)) * k))

    # Diagonal gradient layer (top-left hi -> mid -> bottom-right deep)
    def _sc(c):
        return tuple(max(0, min(255, int(v * bright))) for v in c)

    hi_c, mid_c, deep_c = _sc(hi_rgb), _sc(mid_rgb), _sc(deep_rgb)
    grad = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grad)
    for y in range(S):
        t = y / max(S - 1, 1)
        if t < 0.5:
            u = t * 2
            col = tuple(int(hi_c[i] + (mid_c[i] - hi_c[i]) * u) for i in range(3)) + (255,)
        else:
            u = (t - 0.5) * 2
            col = tuple(int(mid_c[i] + (deep_c[i] - mid_c[i]) * u) for i in range(3)) + (255,)
        gd.line([(0, y), (S - 1, y)], fill=col)

    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).polygon(pts, fill=255)
    img.paste(grad, (0, 0), mask)

    # Subtle specular highlight near upper-left of the body
    sheen = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sd = ImageDraw.Draw(sheen)
    sd.ellipse([9.0 * k, 9.2 * k, 16.5 * k, 14.5 * k], fill=(255, 255, 255, 88))
    sheen_masked = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sheen_masked.paste(sheen, (0, 0), mask)
    img = Image.alpha_composite(img, sheen_masked)

    # Crisp white outline
    od = ImageDraw.Draw(img)
    od.polygon(pts, outline=(255, 255, 255, 240), width=max(1, int(1.6 * k)))

    # Inner state glyph
    if glyph == "check":
        od.line([(12.5 * k, 16.2 * k), (15.0 * k, 18.8 * k), (19.8 * k, 13.4 * k)],
                fill=(255, 255, 255, 255), width=max(2, int(2.2 * k)), joint="curve")
    elif glyph == "bang":
        od.rounded_rectangle([14.9 * k, 11.4 * k, 17.1 * k, 17.2 * k], radius=int(1.0 * k), fill=(255, 255, 255, 255))
        od.ellipse([14.8 * k, 18.6 * k, 17.2 * k, 21.0 * k], fill=(255, 255, 255, 255))
    elif glyph == "pause":
        od.rounded_rectangle([12.8 * k, 12.6 * k, 15.0 * k, 19.4 * k], radius=int(0.8 * k), fill=(255, 255, 255, 255))
        od.rounded_rectangle([17.0 * k, 12.6 * k, 19.2 * k, 19.4 * k], radius=int(0.8 * k), fill=(255, 255, 255, 255))

    return img.resize((size, size), Image.Resampling.LANCZOS)


def _state_drop_palette(state: int) -> tuple[tuple[int, int, int], tuple[int, int, int], tuple[int, int, int], str]:
    if state == QUESTION:
        return ((255, 214, 110), HOLD, (224, 152, 10), "pause")
    if state == ERROR:
        return ((255, 130, 155), CUTAWAY, (215, 48, 84), "bang")
    if state == DONE:
        return ((96, 224, 168), LANDED, (31, 169, 113), "check")
    if state == IDLE:
        return ((170, 176, 190), INK_MUTED, (104, 110, 126), "")
    if state == THINKING:
        return ((170, 206, 255), SKY, (82, 138, 240), "")
    return (CANOPY_HI, CANOPY, CANOPY_DEEP, "")


def tray_image(color: tuple[int, int, int], bright: float = 1.0) -> "object":
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([4, 4, 60, 60], radius=16, fill=(22, 24, 32, 255),
                        outline=(62, 68, 84, 255), width=2)
    hi = tuple(min(255, int(v + (255 - v) * 0.28)) for v in color)
    deep = tuple(max(0, int(v * 0.78)) for v in color)
    drop = _render_drop_rgba(44, hi, color, deep, bright=bright)
    img.alpha_composite(drop, (10, 10))
    return img


# ------------------------------------------------------------ companion ---

class Companion:
    def __init__(self, args) -> None:
        import tkinter as tk

        self.tk = tk
        self.args = args
        self.runs_dir = Path(args.runs)
        self.q: queue.Queue = queue.Queue()
        self.tray_q: queue.Queue = queue.Queue()  # UI actions, tkinter thread
        self.tray_evt_q: queue.Queue = queue.Queue()  # state/level, tray pump thread
        self.stop = threading.Event()
        self.proc: subprocess.Popen | None = None  # child session, if any
        self._child_origin = ""  # "run" (--run child) or "tray" (click-to-launch)
        self.last_err = ""  # last fatal child line, shown when it exits non-zero
        self._next_signal_check = 0.0  # throttle for the shortcut-IPC signal file

        # session state
        self.state = IDLE
        self.state_detail = ""
        self.state_t = time.monotonic()
        self.heard: str | None = None
        self.task: str | None = None
        self.provider = ""
        self.live = False
        self.plan_total = 0
        self.plan_done = 0
        self.feed: list[tuple[str, str]] = []  # (text, ok|warn|bad)
        self.flash: tuple[str, float] | None = None  # (text, until)
        self.wake_until = 0.0  # monotonic deadline for the wake/follow-up window
        self._return_listen_at = 0.0  # return DONE -> LISTENING in continuous mode
        self._continuous_hint = False
        self.display_w = 0
        self.display_h = 0
        self.max_edge = 0
        self.frame_w = 0
        self.frame_h = 0

        # terminal-confirmation bridge (--run mode): the child's stdin is a
        # pipe; a pending [confirm] question gets a small focusable window
        # where the user answers with the y/n keys.
        self.confirm_win = None  # tk.Toplevel while a question is pending
        self.confirm_deadline = 0.0

        # mic level (dBFS) — set by voice_level events, eased for display
        self.level_db = -120.0
        self.level_shown = -120.0
        self.level_t = 0.0
        self._tray_step = -1
        self._tray_step_t = 0.0

        # cursor animation state (window-relative coordinates)
        self.vx, self.vy, self.vw, self.vh = virtual_screen()
        self.target: tuple[float, float] | None = None
        self.click_pending: tuple[float, float] | None = None
        self.trail: deque = deque(maxlen=16)  # (x, y, t0)
        self.ripples: list[dict] = []
        self.flashes: list[dict] = []
        self.last_interrupt_shown = 0.0
        self._canvas_drawn = False

        # render gating — the anti-freeze core
        self._logs_next = 0.0
        self._topmost_next = 0.0
        self._user_hidden = False
        self._banner_dirty = True
        self._banner_next = 0.0
        self._panel_accent: str | None = None
        self._panel_img = None
        self._drop_cursor_imgs: dict[int, object] = {}
        self._drop_badge_imgs: dict[int, object] = {}

        # log tailing
        self.cur_file: Path | None = None
        self.offset = 0

        self._build_windows()
        self._start_tray()
        if args.selftest:
            self._start_selftest()
        elif args.run:
            self._spawn_child()
        self._poll()

    # ---------------------------------------------------------- windows --

    def _build_windows(self) -> None:
        tk = self.tk
        self.root = tk.Tk()
        self.root.withdraw()  # master stays hidden; we use two toplevels

        # click-through canvas for cursor + ripples. Withdrawn first: every
        # style is applied while unmapped, then the window is shown once.
        self.canvas_on = not self.args.no_cursor
        self.canvas_win = tk.Toplevel(self.root)
        self.canvas_win.withdraw()
        self.canvas_win.overrideredirect(True)
        self.canvas_win.configure(bg=TRANSPARENT_KEY)
        self.canvas_win.attributes("-transparentcolor", TRANSPARENT_KEY)
        self.canvas_win.attributes("-topmost", True)
        self.canvas_win.protocol("WM_DELETE_WINDOW", lambda: None)
        if self.args.selftest:
            cw, ch = 480, 220
            self.sx = self.vx + (self.vw - cw) // 2
            self.sy = self.vy + (self.vh - ch) // 2
            self.canvas_win.geometry(f"{cw}x{ch}+{self.sx}+{self.sy}")
        else:
            cw, ch = self.vw, self.vh
            self.sx = self.vx
            self.sy = self.vy
            self.canvas_win.geometry(f"{cw}x{ch}+{self.vx}+{self.vy}")
        self.cw, self.ch = cw, ch
        self.cx, self.cy = cw / 2, ch / 2
        self.cv = tk.Canvas(self.canvas_win, width=cw, height=ch,
                            bg=TRANSPARENT_KEY, highlightthickness=0, bd=0)
        self.cv.pack(fill="both", expand=True)
        style_click_through(self.canvas_win, self.args.exclude_capture)

        # status banner (compact sleek glass pill inspired by macOS Freefall)
        self.banner_on = not self.args.no_banner
        self.banner_w, self.banner_h = 520, 108
        if self.banner_on:
            self.banner = tk.Toplevel(self.root)
            self.banner.withdraw()
            self.banner.overrideredirect(True)
            self.banner.configure(bg=TRANSPARENT_KEY)
            self.banner.attributes("-transparentcolor", TRANSPARENT_KEY)
            self.banner.attributes("-topmost", True)
            self.banner.protocol("WM_DELETE_WINDOW", lambda: None)
            self._place_banner()
            self.bc = tk.Canvas(self.banner, width=self.banner_w, height=self.banner_h,
                                bg=TRANSPARENT_KEY, highlightthickness=0, bd=0)
            self.bc.pack(fill="both", expand=True)
            style_click_through(self.banner, self.args.exclude_capture)

        self.root.protocol("WM_DELETE_WINDOW", self.quit)
        self.root.update_idletasks()
        self.canvas_win.deiconify()
        if self.banner_on:
            self.banner.deiconify()
        self.root.update()
        # Tk's -topmost alone did not reliably raise these windows on this
        # machine (they ended up behind the foreground app); lift + force the
        # z-order with HWND_TOPMOST, exactly like the visibility probe did.
        self.canvas_win.lift()
        self._force_topmost(self.canvas_win)
        if self.banner_on:
            self.banner.lift()
            self._force_topmost(self.banner)
        if self.args.debug:
            self._report_windows()
        self.root.update()
        self._draw_banner(time.monotonic())
        if self.canvas_on:
            self._frame(time.monotonic())

    def _force_topmost(self, win) -> None:
        user32.SetWindowPos(root_hwnd(win), ctypes.c_void_p(-1), 0, 0, 0, 0,
                            SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

    def _report_windows(self) -> None:
        for name, win in (("canvas", self.canvas_win),
                          ("banner", getattr(self, "banner", None))):
            if win is None:
                continue
            hwnd = root_hwnd(win)
            ex = user32.GetWindowLongPtrW(hwnd, GWL_EXSTYLE)
            print(f"companion[{name}]: hwnd={hex(hwnd)} "
                  f"visible={bool(user32.IsWindowVisible(hwnd))} "
                  f"viewable={win.winfo_viewable()} exstyle={hex(ex)} "
                  f"topmost_bit={bool(ex & 0x8)} "
                  f"geo={win.winfo_x()},{win.winfo_y()} "
                  f"{win.winfo_width()}x{win.winfo_height()}", flush=True)

    def _place_banner(self) -> None:
        x = self.vx + (self.vw - self.banner_w) // 2
        y = self.vy + 14
        self.banner.geometry(f"{self.banner_w}x{self.banner_h}+{x}+{y}")

    def _toggle_overlay(self) -> None:
        if not self.banner_on:
            return
        if self.banner.winfo_viewable():
            self._user_hidden = True
            self.banner.withdraw()
            if self.canvas_on:
                self.canvas_win.withdraw()
        else:
            self._user_hidden = False
            self.banner.deiconify()
            self.banner.attributes("-topmost", True)
            if self.canvas_on:
                self.canvas_win.deiconify()
                self.canvas_win.attributes("-topmost", True)
            self.root.update_idletasks()
            self.banner.lift()
            self._force_topmost(self.banner)
            if self.canvas_on:
                self.canvas_win.lift()
                self._force_topmost(self.canvas_win)

    # ------------------------------------------------------------- tray --

    def _start_tray(self) -> None:
        try:
            import pystray
        except Exception as exc:  # pragma: no cover
            print(f"companion: tray unavailable ({exc}); overlay only", flush=True)
            return

        self.icon = None
        menu = (
            pystray.MenuItem(lambda _i: self._tray_title(), lambda _i: None, enabled=False),
            pystray.MenuItem("Show / hide overlay", self._tray_toggle),
            pystray.MenuItem("Start voice session", self._tray_start_voice),
            pystray.MenuItem("Start Push-to-Talk (Ctrl+Space)", self._tray_start_ptt),
            pystray.MenuItem("Start Full-Duplex Live Voice", self._tray_start_live),
            pystray.MenuItem("Stop session", self._tray_stop_session),
            pystray.MenuItem("Quit", self._tray_quit),
        )

        def run() -> None:
            self.icon = pystray.Icon(
                "freefall", tray_image(STATE_COLORS[IDLE]), self._tray_title(), menu
            )

            # pump: apply tray updates posted by the tkinter thread
            def pump() -> None:
                last_state = None
                last_bright = 1.0
                while not self.stop.is_set():
                    try:
                        kind, payload = self.tray_evt_q.get(timeout=0.25)
                    except queue.Empty:
                        kind = None
                    try:
                        if kind == "state" and payload != last_state:
                            last_state = payload
                            if payload != LISTENING:
                                last_bright = 1.0  # level brightness is listening-only
                            self.icon.icon = tray_image(STATE_COLORS[payload], last_bright)
                            self.icon.title = self._tray_title()
                            self.icon.update_menu()
                        elif kind == "level":
                            bright = 0.5 + 0.125 * payload  # step 0..4 -> 0.5..1.0
                            if bright != last_bright:
                                last_bright = bright
                                self.icon.icon = tray_image(STATE_COLORS[LISTENING], bright)
                    except Exception:
                        pass

            threading.Thread(target=pump, daemon=True).start()
            self.icon.run()

        threading.Thread(target=run, daemon=True).start()

    def _tray_title(self) -> str:
        detail = f" — {self.state_detail}" if self.state_detail else ""
        return f"Freefall: {STATE_LABEL.get(self.state, '')}{detail}"

    def _tray_toggle(self, _icon=None, _item=None) -> None:
        self.tray_q.put(("toggle", None))

    def _tray_start_voice(self, _icon=None, _item=None) -> None:
        self.tray_q.put(("start-voice", None))

    def _tray_start_ptt(self, _icon=None, _item=None) -> None:
        self.tray_q.put(("start-ptt", None))

    def _tray_start_live(self, _icon=None, _item=None) -> None:
        self.tray_q.put(("start-live", None))

    def _tray_stop_session(self, _icon=None, _item=None) -> None:
        self.tray_q.put(("stop-session", None))

    def _tray_quit(self, _icon=None, _item=None) -> None:
        self.tray_q.put(("quit", None))

    # ------------------------------------------------------------ child --

    # What the tray's voice items launch: continuous listening, PTT, or full-duplex Live.
    TRAY_VOICE_ARGS = ["--voice", "--live", "--yes-live", "--continuous", "--wake-word", "auto", "--speak", "--max-turns", "10"]
    TRAY_PTT_ARGS = ["--voice", "--live", "--yes-live", "--continuous", "--ptt", "--speak", "--max-turns", "10"]
    TRAY_LIVE_ARGS = ["--live", "--yes-live", "--live-voice"]

    def _spawn_child(self, run_args=None, origin: str = "run") -> None:
        args = run_args if run_args is not None else self.args.run
        cmd = [sys.executable, "-m", "freefall.cli", *args]
        print(f"companion: spawning ({origin}): {' '.join(cmd)}", flush=True)
        proc = subprocess.Popen(
            cmd,
            cwd=self.args.cwd,
            stdin=subprocess.PIPE,  # [confirm] answers come from the overlay
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            env={**__import__("os").environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
            bufsize=1,
        )
        self.proc = proc
        self._child_origin = origin
        self.last_err = ""

        def reader() -> None:
            # Local `proc`: a later respawn must not swap the process this
            # reader waits on.
            assert proc.stdout is not None
            for line in proc.stdout:
                try:
                    sys.stdout.write(line)
                    sys.stdout.flush()
                except Exception:
                    pass
                self.q.put(("stdout", line))
            code = proc.wait()
            self.q.put(("child_done", code))

        threading.Thread(target=reader, daemon=True).start()

    def _start_tray_session(self, args=None) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self._flash("a session is already running", 3.0)
            return
        self._spawn_child(args if args is not None else self.TRAY_VOICE_ARGS, origin="tray")

    def _stop_tray_session(self) -> None:
        if self.proc is None or self.proc.poll() is not None:
            self._flash("no session to stop", 3.0)
            return
        self._flash("stopping session…", 3.0)
        self.proc.terminate()

    def _check_signal(self) -> None:
        """Shortcut IPC: another process asked this companion to start a
        session (desktop icon clicked while one is already running)."""
        payload = read_signal()
        if payload is None or payload.get("action") != "start-voice":
            return
        if self.proc is not None and self.proc.poll() is None:
            self._flash("a session is already running", 3.0)
            return
        self._spawn_child(payload.get("args") or self.TRAY_VOICE_ARGS, origin="tray")

    # ---------------------------------------------------------- selftest --

    def _start_selftest(self) -> None:
        """Small-window styling check: never touches the fullscreen path.
        If the transparency/color key works, you see a bouncing dot inside a
        small see-through window; if styling is broken, a black rectangle."""
        secs = max(5, int(self.args.selftest_secs))
        print(f"companion: SELFTEST — small test window for {secs}s, "
              "auto-closing. Ctrl+C here aborts immediately.", flush=True)
        self.set_state(ACTING, "Canopy Drop preview")
        self._flash("macOS Freefall Drop cursor + Glass Pill banner", 8.0)
        corners = [(60, 60), (420, 60), (420, 160), (60, 160)]
        i = 0

        def bounce() -> None:
            nonlocal i
            if self.stop.is_set():
                return
            x, y = corners[i % len(corners)]
            i += 1
            self.target = (float(x), float(y))
            self.click_pending = (float(x), float(y))
            self._canvas_drawn = True
            self.root.after(950, bounce)

        self.root.after(600, bounce)
        self.root.after(secs * 1000, self.quit)

    # ----------------------------------------------------------- events --

    def set_state(self, state: int, detail: str = "") -> None:
        if state != self.state or detail != self.state_detail:
            self.state = state
            self.state_detail = detail
            self.state_t = time.monotonic()
            self.tray_evt_q.put(("state", state))
            if state != LISTENING:
                self._tray_step = -1
            self._banner_dirty = True

    def _flash(self, text: str, secs: float = 1.6) -> None:
        self.flash = (text, time.monotonic() + secs)
        self._banner_dirty = True

    def handle_event(self, ev: dict) -> None:
        t = ev.get("type")
        if t == "session":
            cfg = ev.get("config", {})
            self.provider = ev.get("provider", "")
            self.live = bool(ev.get("live"))
            self.heard = None
            self.task = None
            self.feed = []
            self.plan_total = self.plan_done = 0
            self.wake_until = 0.0
            self._return_listen_at = 0.0
            self.max_edge = int(cfg.get("max_edge") or 0)
            self.frame_w = 0
            self.frame_h = 0
            st = cfg.get("stt") or ""
            self.set_state(LISTENING if st else IDLE,
                           "speak a command" if st else "session connected")
        elif t == "voice_wake":
            win_s = float(ev.get("window_s", 30.0) or 30.0)
            self.wake_until = time.monotonic() + win_s
            self._continuous_hint = True
            self.set_state(LISTENING, "awake — speak now")
        elif t == "voice_listening":
            win_s = float(ev.get("window_s", 0.0) or 0.0)
            self._continuous_hint = True
            self._return_listen_at = 0.0
            self.task = ""
            self.heard = None
            self.feed = []
            self.flash = None
            if win_s > 0:
                self.wake_until = time.monotonic() + win_s
                self.set_state(LISTENING, "ready for next")
            else:
                self.set_state(LISTENING, "speak a command")
        elif t == "voice_ignored":
            if ev.get("reason") == "noise":
                return
            said = (ev.get("text") or "").strip()
            if said:
                self.heard = said
                self._flash(f"ignored chatter: “{said[:42]}”", 3.0)
            self.set_state(LISTENING, "speak a command")
        elif t == "turn":
            ctx = ev.get("context", "")
            tm = re.search(r"^Task:\s*(.+)$", ctx, re.M)
            if tm:
                self.task = tm.group(1).strip()
                self.heard = None
                self.flash = None
            m = re.search(r"\((\d+)x(\d+) px\)", ctx)
            if m:
                self.display_w, self.display_h = int(m.group(1)), int(m.group(2))
                me = getattr(self, "max_edge", 0)
                if me > 0 and max(self.display_w, self.display_h) > me:
                    scale = me / max(self.display_w, self.display_h)
                    self.frame_w = int(round(self.display_w * scale))
                    self.frame_h = int(round(self.display_h * scale))
            self._return_listen_at = 0.0
            self.set_state(THINKING, self._short_provider())
        elif t == "turn_done":
            text = ev.get("text", "")
            self.plan_total = len([ln for ln in text.splitlines() if ln.strip()])
            self.plan_done = 0
        elif t == "pointer":
            px = ev.get("x")
            py = ev.get("y")
            if px is not None and py is not None:
                tx = float(px) - self.sx
                ty = float(py) - self.sy
                self.target = (tx, ty)
                if ev.get("click"):
                    self.click_pending = (tx, ty)
                self._canvas_drawn = True
            self.set_state(ACTING, ev.get("verb", "acting"))
        elif t == "timing":
            self.plan_done = ev.get("index", self.plan_done + 1)
            cmd = ev.get("command", "")
            extra = ev.get("extra", {}) or {}
            verdict = extra.get("verdict", "allow")
            kind = "ok" if verdict == "allow" else ("warn" if verdict == "confirm" else "bad")
            self.feed.append((cmd, kind))
            self.feed = self.feed[-3:]
            self.set_state(ACTING, f"{self.plan_done}/{self.plan_total}" if self.plan_total else cmd)
            if verdict == "confirm":
                self._flash("⚠ needs confirmation — answer Y/N on the prompt", 6.0)
            sxy = extra.get("screen_xy")
            if isinstance(sxy, list) and len(sxy) == 2:
                tx = float(sxy[0]) - self.sx
                ty = float(sxy[1]) - self.sy
                self.target = (tx, ty)
                if any(cmd.startswith(v) for v in ("click", "double", "press #", "focus #", "type #")):
                    self.click_pending = (tx, ty)
            else:
                self._animate_for(cmd)
        elif t == "asked":
            said = ev.get("said", "")
            self.set_state(QUESTION, said[:80])
        elif t == "rejected":
            self.feed.append((f"REFUSED {ev.get('raw', '')} — {ev.get('reason', '')}", "bad"))
            self.feed = self.feed[-3:]
            self._banner_dirty = True
        elif t == "interrupt":
            # Only surface pauses while the agent is actively thinking/acting,
            # never while the user is casually moving the mouse in LISTENING.
            if self.state in (THINKING, ACTING):
                now = time.monotonic()
                if now - self.last_interrupt_shown > 3.0:
                    self.last_interrupt_shown = now
                    self._flash("paused — waiting for you", 1.6)
        elif t == "provider_error":
            self.set_state(ERROR, ev.get("error", "")[:90])
        elif t == "run_done":
            status = ev.get("status", "")
            summary = ev.get("summary", "") or ""
            if "step_done" in summary or summary.lower().startswith("verified complete"):
                summary = "Done"
            if status == "done":
                self.set_state(DONE, summary[:72])
                if self._continuous_hint:
                    self._return_listen_at = time.monotonic() + 3.2
            else:
                self.set_state(ERROR, f"{status}: {summary[:70]}")
                if self._continuous_hint:
                    self._return_listen_at = time.monotonic() + 4.5
        elif t == "voice_level":
            try:
                db = float(ev.get("db", -120.0))
            except (TypeError, ValueError):
                return
            self.level_db = db
            self.level_t = time.monotonic()
            self._banner_dirty = True

    def _short_provider(self) -> str:
        p = getattr(self, "provider", "") or ""
        if ":" in p:
            p = p.split(":", 1)[1]
        return p.replace("-preview", "")

    def handle_stdout(self, line: str) -> None:
        line = TS_PREFIX.sub("", line.rstrip("\n"))
        m = VOICE_INTENT.match(line)
        if m:
            self.heard = m.group(1)
            self._flash(f"heard: “{self.heard[:52]}”", 4.0)
            # Only switch to THINKING for an actual intent (non-continuous mode)
            # or when `task:` / `turn` arrives; raw `voice final:` may be ignored.
            if line.startswith("voice intent:"):
                self.set_state(THINKING, self._short_provider())
            else:
                self._banner_dirty = True
            return
        m = WAKE_LINE.match(line)
        if m:
            win_s = float(m.group(1))
            self.wake_until = time.monotonic() + win_s
            self._continuous_hint = True
            self.set_state(LISTENING, "awake — speak now")
            return
        m = TURN_FRAME_RE.match(line)
        if m:
            self.frame_w, self.frame_h = int(m.group(1)), int(m.group(2))
            return
        m = IGNORED_LINE.match(line)
        if m:
            said = (m.group(1) or "").strip()
            if said:
                self.heard = said
                self._flash(f"ignored chatter: “{said[:42]}”", 3.0)
            else:
                self._flash("ignored background speech", 3.0)
            self.set_state(LISTENING, "speak a command")
            return
        m = LISTENING_LINE.match(line)
        if m:
            self._continuous_hint = True
            self._return_listen_at = 0.0
            self.task = ""
            self.heard = None
            self.feed = []
            self.flash = None
            detail = "ready for next" if time.monotonic() < self.wake_until else "speak a command"
            self.set_state(LISTENING, detail)
            return
        if line.startswith("task: "):
            self.task = line[6:]
            self.heard = None
            self.flash = None
            self.feed = []
            self.wake_until = 0.0
            self._return_listen_at = 0.0
            self.set_state(THINKING, self._short_provider())
            return
        m = VOICE_LEVEL_OUT.match(line)
        if m:
            self.level_db = float(m.group(1))
            self.level_t = time.monotonic()
            self._banner_dirty = True
            return
        m = RESULT_LINE.match(line)
        if m:
            if m.group(1) in ("done",):
                self.set_state(DONE, "session finished")
            elif m.group(1) in ("error", "stopped"):
                self.set_state(ERROR, m.group(1))
            return
        m = PROV_ERR.match(line)
        if m:
            self.set_state(ERROR, m.group(1)[:90])
            return
        if VOICE_FATAL.match(line):
            if "Still listening" in line:
                self._flash(line[:72], 4.0)  # recoverable warning; session goes on
            else:
                self.last_err = line[:160]
                self.set_state(ERROR, line[:90])
            return
        m = CONFIRM_LINE.match(line)
        if m:
            self._ask_confirm(m.group(1))
            return

    # ---------------------------------------------------- confirm bridge ---

    def _ask_confirm(self, question: str) -> None:
        """Show the gate's [confirm] question in a small focusable window;
        the y/n keys answer it through the child's stdin pipe. This is the
        one place the companion may take focus: an unanswerable safety
        question would stall the session (a missing answer counts as no)."""
        self._close_confirm()
        tk = self.tk
        win = tk.Toplevel(self.root)
        self.confirm_win = win
        self.confirm_deadline = time.monotonic() + CONFIRM_TIMEOUT_S
        win.title("Freefall — confirm")
        win.configure(bg="#1b1e27")
        w = 560
        x = self.vx + (self.vw - w) // 2
        y = self.vy + 160
        win.geometry(f"{w}x120+{x}+{y}")
        win.attributes("-topmost", True)
        tk.Label(win, text="Freefall wants to run:", bg="#1b1e27",
                 fg="#ffd60a", font=("Segoe UI", 11, "bold"),
                 anchor="w", justify="left").pack(fill="x", padx=16, pady=(14, 2))
        tk.Label(win, text=question[:160], bg="#1b1e27", fg="#e8eaf0",
                 font=("Segoe UI", 10), anchor="w", justify="left",
                 wraplength=w - 32).pack(fill="x", padx=16)
        tk.Label(win, text="Press  Y  to allow   ·   N or Esc to refuse",
                 bg="#1b1e27", fg="#8b93a3", font=("Segoe UI", 9),
                 anchor="w").pack(fill="x", padx=16, pady=(8, 0))
        win.bind("<Key>", self._confirm_key)
        win.deiconify()
        win.lift()
        try:
            win.focus_force()
        except Exception:
            pass
        self.set_state(QUESTION, question[:70])
        self._banner_dirty = True

    def _confirm_key(self, event) -> None:
        key = event.keysym.lower()
        if key in ("y", "escape", "n"):
            self._answer_confirm("y\n" if key == "y" else "n\n")

    def _answer_confirm(self, answer: str) -> None:
        proc = getattr(self, "proc", None)
        try:
            if proc is not None and proc.stdin is not None:
                proc.stdin.write(answer)
                proc.stdin.flush()
        except Exception as exc:
            if self.args.debug:
                print(f"companion: confirm answer failed: {exc}", flush=True)
        self._flash(f"confirmed: {'yes' if answer.startswith('y') else 'no'}", 3.0)
        self._close_confirm()
        self.set_state(ACTING, "waiting for the agent")

    def _close_confirm(self) -> None:
        win = self.confirm_win
        self.confirm_win = None
        self.confirm_deadline = 0.0
        if win is not None:
            try:
                win.destroy()
            except Exception:
                pass

    # --------------------------------------------------------- cursor ----

    def _grid_to_screen(self, gx: float, gy: float) -> tuple[float, float]:
        """Frame-pixel (or 0-1000 grid if frame size is unknown) -> canvas pixels.
        In `runs/*.jsonl`, `timing` events log the executor's frame coordinates
        (e.g. 0..1280 x 0..720), NOT 0..1000 normalized grid coordinates."""
        w = self.display_w or self.cw
        h = self.display_h or self.ch
        fw = getattr(self, "frame_w", 0) or 1000.0
        fh = getattr(self, "frame_h", 0) or 1000.0
        return gx / fw * w, gy / fh * h

    def _animate_for(self, cmd: str) -> None:
        now = time.monotonic()
        m = CLICK_RE.match(cmd) or POINT_RE.match(cmd)
        if m:
            x, y = self._grid_to_screen(int(m.group(1)), int(m.group(2)))
            self.target = (x, y)
            if cmd.split()[0] != "move" and not cmd.startswith("point"):
                self.click_pending = (x, y)
            return
        m = DRAG_RE.match(cmd)
        if m:
            x1, y1 = self._grid_to_screen(int(m.group(1)), int(m.group(2)))
            x2, y2 = self._grid_to_screen(int(m.group(3)), int(m.group(4)))
            self.target = (x2, y2)
            self.cx, self.cy = x1, y1  # jump to the drag start
            self.ripples.append({"x": x1, "y": y1, "t0": now})
            self.click_pending = (x2, y2)
            return
        m = SCROLL_RE.match(cmd)
        if m:
            x, y = self._grid_to_screen(int(m.group(1)), int(m.group(2)))
            self.target = (x, y)
            self.ripples.append({"x": x, "y": y, "t0": now})
            return
        m = INSPECT_RE.match(cmd)
        if m:
            gx, gy, gw, gh = (int(m.group(i)) for i in range(1, 5))
            x, y = self._grid_to_screen(gx, gy)
            x2, y2 = self._grid_to_screen(gx + gw, gy + gh)
            self.flashes.append({"x1": x, "y1": y, "x2": x2, "y2": y2, "t0": now})

    def _anim_active(self, now: float) -> bool:
        if self.target is not None:
            return True
        if self.state == ACTING and not self.args.selftest:
            return True
        if any(now - rp["t0"] < RIPPLE_S for rp in self.ripples):
            return True
        if any(now - fl["t0"] < FLASH_S for fl in self.flashes):
            return True
        if self.trail and now - self.trail[-1][2] < TRAIL_S:
            return True
        return False

    def _get_drop_cursor(self, state: int):
        """Cached 36x36 PhotoImage of Freefall's Drop cursor composited cleanly
        onto TRANSPARENT_KEY (hard alpha edge avoids color-key haloing in Tk)."""
        img_tk = self._drop_cursor_imgs.get(state)
        if img_tk is not None:
            return img_tk
        from PIL import Image

        hi, mid, deep, glyph = _state_drop_palette(state)
        rgba = _render_drop_rgba(36, hi, mid, deep, glyph=glyph)
        key_rgb = (1, 2, 3)
        bg = Image.new("RGB", rgba.size, key_rgb)
        alpha = rgba.split()[3]
        hard = alpha.point(lambda a: 255 if a >= 110 else 0)
        bg.paste(rgba.convert("RGB"), (0, 0), hard)
        buf = io.BytesIO()
        bg.save(buf, format="PNG")
        img_tk = self.tk.PhotoImage(data=buf.getvalue())
        self._drop_cursor_imgs[state] = img_tk
        return img_tk

    def _get_drop_badge(self, state: int):
        """Cached 38x38 PhotoImage of Freefall's Drop badge composited onto the
        banner card surface (soft anti-aliased edges)."""
        img_tk = self._drop_badge_imgs.get(state)
        if img_tk is not None:
            return img_tk
        from PIL import Image

        hi, mid, deep, glyph = _state_drop_palette(state)
        rgba = _render_drop_rgba(36, hi, mid, deep, glyph=glyph)
        # Composite onto the banner's top-left dark glass color (#1A1D26)
        bg = Image.new("RGBA", rgba.size, (26, 29, 38, 255))
        comp = Image.alpha_composite(bg, rgba).convert("RGB")
        buf = io.BytesIO()
        comp.save(buf, format="PNG")
        img_tk = self.tk.PhotoImage(data=buf.getvalue())
        self._drop_badge_imgs[state] = img_tk
        return img_tk

    def _frame(self, now: float) -> None:
        cv = self.cv
        # ease cursor swiftly toward target (parallel lockstep with action)
        if self.target is not None:
            tx, ty = self.target
            dx, dy = tx - self.cx, ty - self.cy
            dist = (dx * dx + dy * dy) ** 0.5
            step = 0.65
            self.cx += dx * step
            self.cy += dy * step
            self.trail.append((self.cx, self.cy, now))
            if dist < 4.0:
                self.cx, self.cy = tx, ty
                self.target = None
                if self.click_pending is not None:
                    px, py = self.click_pending
                    self.ripples.append({"x": px, "y": py, "t0": now})
                    self.click_pending = None
        elif self.state == ACTING and not self.args.selftest:
            pos = get_cursor_pos()
            if pos is not None:
                self.cx = pos[0] - self.sx
                self.cy = pos[1] - self.sy

        # fading Canopy Orange comet trail
        cv.delete("trail")
        self.trail = deque((p for p in self.trail if now - p[2] < TRAIL_S), maxlen=18)
        n = len(self.trail)
        for i, (px, py, _t0) in enumerate(self.trail):
            age = (i + 1) / max(n, 1)  # 0 oldest .. 1 newest
            r = 2.0 + 4.2 * age
            cv.create_oval(px - r, py - r, px + r, py + r,
                           outline="", fill=lerp_color((1, 2, 3), CANOPY, age * 0.85),
                           width=0, tags="trail")
        # Canopy Orange click ripples (double ring)
        cv.delete("ripple")
        self.ripples = [rp for rp in self.ripples if now - rp["t0"] < RIPPLE_S]
        for rp in self.ripples:
            p = (now - rp["t0"]) / RIPPLE_S
            r = 8 + 44 * p
            cv.create_oval(rp["x"] - r, rp["y"] - r, rp["x"] + r, rp["y"] + r,
                           outline=lerp_color(CANOPY_HI, (1, 2, 3), p),
                           fill="", width=3, tags="ripple")
            if p > 0.12:
                r2 = 4 + 26 * (p - 0.12)
                cv.create_oval(rp["x"] - r2, rp["y"] - r2, rp["x"] + r2, rp["y"] + r2,
                               outline=lerp_color(CANOPY, (1, 2, 3), p),
                               fill="", width=2, tags="ripple")
        # Sky Blue inspect flashes
        cv.delete("flash")
        self.flashes = [fl for fl in self.flashes if now - fl["t0"] < FLASH_S]
        for fl in self.flashes:
            p = (now - fl["t0"]) / FLASH_S
            cv.create_rectangle(fl["x1"], fl["y1"], fl["x2"], fl["y2"],
                                outline=lerp_color(SKY, (1, 2, 3), p),
                                fill="", width=2, tags="flash")
        # the iconic Mac Freefall Drop cursor (tip hotspot at offset 4,4)
        cv.delete("cursor")
        x, y = self.cx, self.cy
        sprite = self._get_drop_cursor(self.state)
        cv.create_image(x - 4, y - 4, anchor="nw", image=sprite, tags="cursor")
        self._canvas_drawn = True

    # ---------------------------------------------------------- banner ---

    def _ensure_panel(self, accent: str) -> None:
        """Sleek dark-glass floating pill background (PIL), cached per accent."""
        if self._panel_accent == accent:
            return
        from PIL import Image, ImageDraw

        w, h = self.banner_w, self.banner_h
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        # deep obsidian glass vertical gradient matching Theme.swift Palette.materialTint
        for y in range(h):
            t = y / max(h - 1, 1)
            col = (int(28 + (18 - 28) * t), int(30 + (20 - 30) * t),
                   int(39 + (27 - 39) * t), 255)
            d.line([(0, y), (w - 1, y)], fill=col)
        # soft top-edge glow tinted lightly with the state accent
        ac = tuple(int(accent[i:i + 2], 16) for i in (1, 3, 5))
        d.line([(20, 1), (w - 21, 1)], fill=(min(255, ac[0] // 2 + 120),
                                             min(255, ac[1] // 2 + 120),
                                             min(255, ac[2] // 2 + 120), 90))
        # subtle hairline border
        d.rounded_rectangle([0, 0, w - 1, h - 1], radius=18,
                            outline=(58, 63, 78, 255), width=1)
        # round the corners cleanly for Tk color-keying
        mask = Image.new("L", (w, h), 0)
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, w - 1, h - 1], radius=18, fill=255)
        key_rgb = (1, 2, 3)
        base = Image.new("RGB", (w, h), key_rgb)
        hard_mask = mask.point(lambda a: 255 if a >= 128 else 0)
        base.paste(img.convert("RGB"), (0, 0), hard_mask)
        buf = io.BytesIO()
        base.save(buf, format="PNG")
        self._panel_img = self.tk.PhotoImage(data=buf.getvalue())
        self._panel_accent = accent

    def _ease_level(self, now: float) -> None:
        target = self.level_db if now - self.level_t <= LEVEL_FRESH_S else -120.0
        self.level_shown += (target - self.level_shown) * 0.45
        if abs(target - self.level_shown) < 0.5:
            self.level_shown = target
        # quantized tray brightness while listening: few updates, visible pulse
        if self.state == LISTENING:
            norm = max(0.0, min(1.0, (self.level_shown - METER_MIN_DB)
                                / (METER_MAX_DB - METER_MIN_DB)))
            step = int(round(norm * 4))
            if step != self._tray_step and now - self._tray_step_t >= 0.25:
                self._tray_step = step
                self._tray_step_t = now
                self.tray_evt_q.put(("level", step))

    def _draw_banner(self, now: float) -> None:
        if not self.banner_on:
            return
        import math

        bc = self.bc
        bc.delete("all")
        w, h = self.banner_w, self.banner_h
        accent = rgb(STATE_COLORS.get(self.state, IDLE))
        self._ensure_panel(accent)
        bc.create_image(0, 0, anchor="nw", image=self._panel_img)

        # Left: iconic Canopy Orange Drop badge with gentle breathing glow ring
        badge = self._get_drop_badge(self.state)
        if self.state == LISTENING:
            pulse = 0.5 + 0.5 * math.sin(now * 3.4)
            ring_r = 21 + pulse * 3.5
            bc.create_oval(36 - ring_r, 34 - ring_r, 36 + ring_r, 34 + ring_r,
                           outline=lerp_color((42, 30, 32), CANOPY, 0.35 + 0.45 * pulse),
                           width=2)
        bc.create_image(18, 16, anchor="nw", image=badge)

        # Top row: crisp state title + live detail / countdown / elapsed
        elapsed = now - self.state_t
        label = STATE_LABEL.get(self.state, "")
        detail = self.state_detail
        if self.state == LISTENING and self.wake_until > now:
            rem = int(round(self.wake_until - now))
            detail = f"awake · {rem}s"
        elif self.state == THINKING and elapsed > 0.3:
            detail = f"{detail} · {elapsed:.1f}s" if detail else f"{elapsed:.1f}s"
        bc.create_text(64, 26, anchor="w", fill="#F3F4F7",
                       font=("Segoe UI Semibold", 12), text=label)
        if detail:
            title_x = 64 + max(62, len(label) * 9 + 12)
            bc.create_text(title_x, 26, anchor="w", fill="#8E96A8",
                           font=("Segoe UI", 9), text=detail[:28])

        # Top right: 12-bar rounded Canopy Orange live mic waveform
        fresh = now - self.level_t <= LEVEL_FRESH_S
        norm = (max(0.0, min(1.0, (self.level_shown - METER_MIN_DB)
                            / (METER_MAX_DB - METER_MIN_DB))) if fresh else 0.0)
        bars = 12
        bw, bgap, bx_end = 4, 3, w - 20
        bx0 = bx_end - bars * (bw + bgap) + bgap
        mid_y = 26
        for i in range(bars):
            wave = 0.55 + 0.45 * math.sin(now * 9.0 + i * 0.72)
            amp = max(0.08, norm * wave) if fresh else 0.08
            half_h = 2 + amp * 11
            bx = bx0 + i * (bw + bgap)
            if fresh and norm > 0.08:
                bar_col = lerp_color(CANOPY_DEEP, CANOPY_HI, min(1.0, amp * 1.15))
            else:
                bar_col = "#2E3342"
            bc.create_line(bx + bw / 2, mid_y - half_h, bx + bw / 2, mid_y + half_h,
                           fill=bar_col, width=bw, capstyle="round")

        # Subtle divider hairline
        bc.create_line(64, 46, w - 20, 46, fill="#262A36", width=1)

        # Middle row: flash > heard quote > task > subtle hint
        line2 = ""
        line2_col = "#B7BDCC"
        if self.flash and self.flash[1] > now:
            line2 = self.flash[0]
            line2_col = rgb(CANOPY_HI) if "ignored" in line2.lower() else "#D8DCE8"
        elif self.task and self.state in (THINKING, ACTING, DONE):
            line2 = self.task
            line2_col = "#E6E9F2"
        elif self.heard:
            line2 = f"“{self.heard}”"
            line2_col = "#D4D9E6"
        elif self.state == LISTENING:
            line2 = "Listening — speak a command (conversation ignored)"
            line2_col = "#737B8F"
        bc.create_text(64, 62, anchor="w", fill=line2_col,
                       font=("Segoe UI", 9), text=line2[:68])

        # Bottom row: latest action feed (up to 2 crisp monospace items)
        if self.feed:
            y = 84
            for text, kind in self.feed[-2:]:
                color = {"ok": "#6ADDA8", "warn": "#FFBB2E", "bad": "#FF7790"}[kind]
                glyph = {"ok": "✓", "warn": "!", "bad": "✗"}[kind]
                bc.create_text(64, y, anchor="w", fill=color, font=("Consolas", 8),
                               text=f"{glyph}  {text[:58]}")
                y += 14
        else:
            meta = f"{self.level_shown:.0f} dB" if fresh else ("ready" if self.state == LISTENING else "")
            if self.provider and self.state != IDLE:
                p_short = self._short_provider()
                meta = f"{p_short}  ·  {meta}" if meta else p_short
            if meta:
                bc.create_text(64, 86, anchor="w", fill="#5E667A",
                               font=("Segoe UI", 8), text=meta)

    # ------------------------------------------------------------ poll ---

    def _poll(self) -> None:
        if self.stop.is_set():
            return
        now = time.monotonic()
        # shortcut IPC: a desktop-click may have asked us to start a session
        if now >= self._next_signal_check:
            self._next_signal_check = now + 0.5
            self._check_signal()
        # queue from child reader
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "stdout":
                    self.handle_stdout(payload)
                elif kind == "child_done":
                    self._close_confirm()
                    self.proc = None
                    if payload == 0:
                        if self._child_origin == "tray":
                            # A click-to-launch session ending must keep the
                            # companion (and tray) alive for the next start.
                            self._flash("voice session ended", 5.0)
                            self.set_state(IDLE, "no session")
                        else:
                            self._flash("session ended (exit 0)", 5.0)
                            self.set_state(IDLE, "exit 0")
                            self.root.after(6000, self.quit)
                    else:
                        # Non-zero exit: show the session's own reason (a
                        # missing microphone, a bad flag), not just the code.
                        msg = self.last_err or f"session ended (exit {payload})"
                        self._flash(msg, 8.0)
                        self.set_state(ERROR, msg[:90])
                        if self._child_origin != "tray":
                            self.root.after(6000, self.quit)
                    self.last_err = ""
        except queue.Empty:
            pass
        # queue from tray
        try:
            while True:
                kind, _payload = self.tray_q.get_nowait()
                if kind == "toggle":
                    self._toggle_overlay()
                elif kind == "start-voice":
                    self._start_tray_session(self.TRAY_VOICE_ARGS)
                elif kind == "start-ptt":
                    self._start_tray_session(self.TRAY_PTT_ARGS)
                elif kind == "start-live":
                    self._start_tray_session(self.TRAY_LIVE_ARGS)
                elif kind == "stop-session":
                    self._stop_tray_session()
                elif kind == "quit":
                    self.quit()
                    return
        except queue.Empty:
            pass
        # return from DONE/ERROR to LISTENING smoothly in continuous mode
        ret_at = getattr(self, "_return_listen_at", 0.0)
        if ret_at and now >= ret_at and self.state in (DONE, ERROR):
            self._return_listen_at = 0.0
            self.task = ""
            self.heard = None
            self.feed = []
            self.flash = None
            detail = "ready for next" if now < getattr(self, "wake_until", 0.0) else "speak a command"
            self.set_state(LISTENING, detail)
        # confirmation timeout -> the safe default ("no")
        if self.confirm_win is not None and now >= self.confirm_deadline:
            self._flash("no confirmation in time — refused", 4.0)
            self._answer_confirm("n\n")
        # keep overlay above maximized Edge/Chrome windows without stealing focus
        if now >= getattr(self, "_topmost_next", 0.0):
            self._topmost_next = now + 1.0
            if not getattr(self, "_user_hidden", False):
                for flag, attr in ((self.canvas_on, "canvas_win"), (self.banner_on, "banner")):
                    win = getattr(self, attr, None)
                    if flag and win is not None:
                        try:
                            hwnd = root_hwnd(win)
                            is_iconic = bool(user32.IsIconic(hwnd)) if (sys.platform == "win32" and hwnd) else False
                            if not win.winfo_viewable() or is_iconic:
                                win.deiconify()
                                win.lift()
                                if attr == "canvas_win":
                                    self._canvas_drawn = True
                                else:
                                    self._banner_dirty = True
                            self._force_topmost(win)
                        except Exception:
                            pass
        # log tail, throttled to 4 Hz
        if now >= self._logs_next:
            self._logs_next = now + 0.25
            self._poll_logs()
        # canvas: only while something animates (+ one final clear pass)
        if self.canvas_on:
            if self._anim_active(now) or self._canvas_drawn:
                self._frame(now)
                if not self._anim_active(now):
                    # last pass: drop the transient items, keep the resting cursor
                    self.cv.delete("trail")
                    self.cv.delete("ripple")
                    self.cv.delete("flash")
                    self._canvas_drawn = False
        # banner: event-driven, or 8 Hz while a state is alive
        if self.banner_on and (
            self._banner_dirty
            or (self.state in ALIVE_STATES and now >= self._banner_next)
        ):
            self._banner_next = now + 0.125
            self._banner_dirty = False
            self._ease_level(now)
            self._draw_banner(now)
        self.root.after(25 if (self.canvas_on and self._anim_active(now)) else 50, self._poll)

    def _poll_logs(self) -> None:
        try:
            files = sorted(self.runs_dir.glob("*.jsonl"), key=lambda p: p.stat().st_mtime)
        except OSError:
            return
        if not files:
            return
        latest = files[-1]
        if latest != self.cur_file:
            self.cur_file = latest
            self.offset = 0
        try:
            size = latest.stat().st_size
        except OSError:
            return
        if size <= self.offset:
            return
        with open(latest, "rb") as fh:
            fh.seek(self.offset)
            data = fh.read()
        text = data.decode("utf-8", "replace")
        if not text.endswith("\n"):
            cut = text.rfind("\n")
            if cut < 0:
                return
            text = text[: cut + 1]
            self.offset += len(text.encode("utf-8", "ignore"))
        else:
            self.offset += len(data)
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            try:
                self.handle_event(ev)
            except Exception as exc:
                if self.args.debug:
                    print(f"companion: event error {type(exc).__name__}: {exc}", flush=True)

    # ------------------------------------------------------------- run ---

    def run(self) -> None:
        self.root.mainloop()

    def quit(self) -> None:
        self.stop.set()
        try:
            if getattr(self, "icon", None) is not None:
                self.icon.visible = False
                self.icon.stop()
        except Exception:
            pass
        proc = getattr(self, "proc", None)
        if proc is not None and proc.poll() is None:
            # The companion spawned this session; ending it here keeps the
            # stdout pipe (and the session) from dying with a broken pipe.
            try:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()
            except Exception:
                pass
        try:
            self.root.destroy()
        except Exception:
            pass


def main() -> int:
    ap = argparse.ArgumentParser(description="freefall companion: tray + overlay")
    ap.add_argument("--runs", default=None,
                    help="runs directory to tail (default: <cwd>/runs)")
    ap.add_argument("--cwd", default=".", help="working directory for the child session")
    ap.add_argument("--run", nargs=argparse.REMAINDER, default=None,
                    help="spawn freefall: everything after -- becomes `python -m freefall.cli` args")
    ap.add_argument("--visible", action="store_true",
                    help="do NOT hide the overlay from screen capture (testing)")
    ap.add_argument("--no-cursor", action="store_true", help="banner + tray only")
    ap.add_argument("--no-banner", action="store_true", help="overlay + tray only")
    ap.add_argument("--selftest", action="store_true",
                    help="small test window instead of the fullscreen overlay")
    ap.add_argument("--selftest-secs", type=int, default=20,
                    help="selftest duration in seconds (default 20)")
    ap.add_argument("--no-dpi", action="store_true",
                    help="do not set process DPI awareness (diagnostics)")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()
    args.run = [a for a in (args.run or []) if a != "--"] or None
    args.exclude_capture = not args.visible
    if args.runs is None:
        args.runs = str(Path(args.cwd) / "runs")

    if not single_instance():
        # Another companion is up. A launch carrying --run (the desktop icon,
        # freefall-voice.cmd) asks the live companion to start the session
        # instead of dying on the mutex: one click always works.
        if args.run:
            send_signal({"action": "start-voice", "args": args.run})
            print("freefall companion is already running — asked it to start the session.", flush=True)
        else:
            print("freefall companion is already running (check the tray).", flush=True)
        return 0
    if not args.no_dpi:
        _dpi_aware()
    app = Companion(args)
    if args.debug:
        print(f"companion: watching {Path(args.runs).resolve()}", flush=True)
    app.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
