"""Full-duplex Gemini Live voice + screen runner for Windows CLI (`--live-voice`).

Reuses `GeminiInteractionsBackend("gemini-live-duplex-1")`:
- Mic in: 16 kHz PCM16 mono streamed continuously (with `voice_level` telemetry).
- Screen in: 1 fps JPEG from `FrameRing` + on-demand Windows UIA elements.
- Speaker out: 24 kHz PCM16 mono with instant barge-in (flushes playback the
  moment the user starts speaking or `interrupted` arrives).
- Tools:
  * `open_app(name)`  — launches real Windows exe (never Setup/Installer).
  * `get_elements()`  — returns numbered clickable UIA elements on screen.
  * `act(lines)`      — parses & runs Freefall commands (`press #N`, `click X Y`,
                        `type "..."`, `press ctrl+t`, `scroll`, `wait`) through
                        the SafetyGate & Executor, emitting `timing` telemetry
                        for the Canopy Orange Drop cursor overlay.
"""

from __future__ import annotations

import asyncio
import collections
import os
import subprocess
import sys
import threading
import time
from typing import Callable

from ..audio.vad import rms_dbfs
from ..commands import LineParser
from ..config import Config
from ..types import ToolSpec
from .interactions import GeminiInteractionsBackend

IN_RATE = 16_000
OUT_RATE = 24_000

_SYSTEM_PROMPT = """You are Freefall, a fast, helpful full-duplex voice assistant controlling a Windows PC.
You see the live screen at 1 fps and hear the user continuously.
Speak very briefly (a few words) when confirming or answering.
To open an installed app (Chrome, Brave, Edge, Telegram, Paint, Notepad, Calculator, File Explorer, Settings, VS Code), call open_app(name).
Before clicking a specific button or link, call get_elements() to get exact numbered UIA element IDs (#1, #2, ...) and then call act(["press #N"]) or act(["type #N \\"text\\""]).
You can also pass raw commands to act(lines), using a 0-1000 grid for pixel coordinates if needed:
  click X Y | double X Y | drag X1 Y1 X2 Y2 | type "text" | press ctrl+t | press win+up | press win+down | press return | scroll X Y 0 DY | wait MS
Rules:
- On Windows, ctrl is the shortcut key; win+up maximizes, win+down minimizes, ctrl+t new tab, ctrl+w close tab, ctrl+shift+tab previous tab.
- When the user says "type X" without asking to search, submit, or press enter, do NOT press return.
- If the user says stop or talks over you, stop immediately.
- Never click Setup/Installer files when asked to open an app; always use open_app(name).
"""

_LIVE_TOOLS = [
    ToolSpec(
        "open_app",
        "Open an installed Windows application directly by name (e.g. 'Brave', 'Chrome', 'Edge', 'Telegram', 'Paint', 'Notepad', 'Calculator', 'File Explorer', 'Settings'). Never runs installers.",
        {
            "type": "object",
            "properties": {"name": {"type": "string", "description": "App name to open."}},
            "required": ["name"],
        },
    ),
    ToolSpec(
        "get_elements",
        "Read the foreground window's live clickable Windows UI Automation elements (IDs like #1, #2, role, label, coordinates).",
        {"type": "object", "properties": {}},
    ),
    ToolSpec(
        "act",
        "Execute 1 to 8 Freefall command lines in order (e.g. 'press #2', 'type #1 \"hello\"', 'press win+up', 'click 500 500').",
        {
            "type": "object",
            "properties": {
                "lines": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Ordered command lines to execute.",
                }
            },
            "required": ["lines"],
        },
    ),
]


class _AudioPlayer:
    """Thread-safe raw PCM16 output buffer with instant flush on barge-in."""

    def __init__(self, rate: int = OUT_RATE) -> None:
        self.rate = rate
        self._buf = bytearray()
        self._lock = threading.Lock()
        self._stream = None

    def start(self) -> None:
        import sounddevice as sd

        def _cb(outdata, frames, _time_info, _status) -> None:
            need = frames * 2  # mono int16
            with self._lock:
                got = min(need, len(self._buf))
                if got:
                    outdata[:got] = self._buf[:got]
                    del self._buf[:got]
                if got < need:
                    outdata[got:need] = b"\x00" * (need - got)

        try:
            self._stream = sd.RawOutputStream(
                samplerate=self.rate,
                channels=1,
                dtype="int16",
                callback=_cb,
            )
            self._stream.start()
        except Exception:
            # Fallback to 48 kHz (simple 2x linear repeat for 24 kHz audio)
            self._stream = None
            self._start_48k()

    def _start_48k(self) -> None:
        import numpy as np
        import sounddevice as sd

        self._upsample = True

        def _cb(outdata, frames, _time_info, _status) -> None:
            need_in = frames  # 2 bytes/sample at 24k -> 4 bytes after 2x dup
            need_out = frames * 2
            with self._lock:
                got = min(need_in, len(self._buf) // 2 * 2)
                raw = bytes(self._buf[:got])
                del self._buf[:got]
            if raw:
                samples = np.frombuffer(raw, dtype=np.int16)
                up = np.repeat(samples, 2).tobytes()
                up = up[:need_out]
                outdata[: len(up)] = up
                if len(up) < need_out:
                    outdata[len(up) : need_out] = b"\x00" * (need_out - len(up))
            else:
                outdata[:need_out] = b"\x00" * need_out

        self._stream = sd.RawOutputStream(
            samplerate=48_000,
            channels=1,
            dtype="int16",
            callback=_cb,
        )
        self._stream.start()

    def push(self, pcm: bytes) -> None:
        if not pcm:
            return
        with self._lock:
            self._buf.extend(pcm)

    def clear(self) -> None:
        with self._lock:
            self._buf.clear()

    def close(self) -> None:
        self.clear()
        if self._stream is not None:
            try:
                self._stream.stop()
                self._stream.close()
            except Exception:
                pass
            self._stream = None


async def run_windows_live(
    args,
    cfg: Config,
    executor,
    gate,
    ring,
    win_elements,
    killswitch,
    tele,
    out: Callable[[str], None],
    resolve_app: Callable[[str], list[str] | None],
) -> int:
    """Run a full-duplex Gemini Live voice + screen session on Windows."""
    import sounddevice as sd

    key = cfg.api_key("gemini")
    if not key:
        out("live voice unavailable: no GEMINI_API_KEY set")
        return 2

    model = getattr(args, "live_model", None) or "gemini-live-duplex-1"
    live = bool(getattr(args, "live", False))
    backend = GeminiInteractionsBackend(model=model, api_key=key, base_url=cfg.base_url("gemini"))
    player = _AudioPlayer(rate=OUT_RATE)
    stop_ev = asyncio.Event()
    loop = asyncio.get_running_loop()

    out(f"live: connecting full-duplex ({model})...")
    try:
        await backend.connect(_SYSTEM_PROMPT, _LIVE_TOOLS)
    except Exception as exc:
        out(f"live voice unavailable: {exc}")
        return 2
    out(f"live: full-duplex connected ({model}) — speak naturally, Esc x2 stops")
    tele.event("voice_listening", wake_word="live", window_s=0.0)

    # Start speaker playback
    try:
        player.start()
    except Exception as exc:
        out(f"warning: speaker output unavailable ({exc}); voice replies muted")

    # Audio input queue
    mic_q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=100)

    def _mic_cb(indata, frames, _time_info, _status) -> None:
        try:
            loop.call_soon_threadsafe(mic_q.put_nowait, bytes(indata))
        except Exception:
            pass

    async def _pump_mic() -> None:
        next_level = 0.0
        with sd.RawInputStream(
            samplerate=IN_RATE,
            channels=1,
            dtype="int16",
            blocksize=IN_RATE // 10,  # 100 ms chunks
            callback=_mic_cb,
        ):
            while not stop_ev.is_set() and not killswitch.stopped:
                try:
                    async with asyncio.timeout(0.2):
                        pcm = await mic_q.get()
                except TimeoutError:
                    continue
                now = time.monotonic()
                if now >= next_level:
                    next_level = now + 0.12
                    tele.event("voice_level", db=round(rms_dbfs(pcm), 1))
                try:
                    await backend.send_audio(pcm, IN_RATE)
                except Exception as exc:
                    out(f"live mic error: {exc}")
                    stop_ev.set()
                    break

    async def _pump_frames() -> None:
        last_seq = -1
        while not stop_ev.is_set() and not killswitch.stopped:
            frame = ring.newest()
            if frame is not None and frame.seq != last_seq:
                last_seq = frame.seq
                try:
                    await backend.send_frame(frame)
                except Exception:
                    break
            await asyncio.sleep(1.0)

    last_table = None

    async def _handle_tool(call_id: str, name: str, targs: dict) -> dict:
        nonlocal last_table
        if name == "open_app":
            app = str(targs.get("name") or "").strip()
            argv = resolve_app(app)
            if argv is None:
                return {"ok": False, "error": f"Unknown app {app!r}. Try act() with press win."}
            if live:
                try:
                    if len(argv) == 1 and argv[0].endswith(":"):
                        os.startfile(argv[0])  # type: ignore[attr-defined]
                    else:
                        subprocess.Popen(argv, close_fds=True)
                except OSError as exc:
                    return {"ok": False, "error": str(exc)}
            out(f"instant: open {argv[0]}")
            tele.event(
                "timing",
                turn=1,
                index=1,
                command=f'open "{app}"',
                extra={"verdict": "allow"},
            )
            return {"ok": True, "opened": app}

        if name == "get_elements":
            frame = ring.newest()
            if win_elements is None or frame is None:
                return {"ok": False, "elements": [], "note": "No UIA table available."}
            table = await win_elements.wait_for(frame.seq, frame.width, frame.height, timeout=0.6)
            if table is None:
                last_table = None
                return {"ok": True, "elements": [], "note": "No elements found; use coordinates."}
            last_table = table
            lines = table.lines("norm1000", limit=120)
            return {"ok": True, "elements": lines, "count": len(lines)}

        if name == "act":
            raw_lines = targs.get("lines") or []
            if isinstance(raw_lines, str):
                raw_lines = [ln for ln in raw_lines.splitlines() if ln.strip()]
            frame = ring.newest()
            if frame is None:
                return {"ok": False, "error": "No screen frame yet."}
            table = None
            if last_table is not None and last_table.fits(frame.width, frame.height):
                table = last_table
            elif win_elements is not None:
                table = await win_elements.wait_for(frame.seq, frame.width, frame.height, timeout=0.6)
                if table is not None:
                    last_table = table
            parser = LineParser(width=frame.width, height=frame.height, space="norm1000", elements=table)
            done: list[str] = []
            errors: list[str] = []
            idx = 0
            for ln in raw_lines[:12]:
                cmds = parser.feed(str(ln).strip() + "\n")
                for cmd in cmds:
                    idx += 1
                    verdict = await gate.check(cmd, frame=frame)
                    if verdict.action == "deny":
                        errors.append(f"denied: {cmd.raw} ({verdict.reason})")
                        tele.event("rejected", raw=cmd.raw, reason=verdict.reason)
                        continue
                    if verdict.action == "confirm":
                        confirm_fn = getattr(gate, "confirm", None)
                        allowed = False
                        if confirm_fn is not None:
                            try:
                                allowed = bool(await confirm_fn(cmd, verdict))
                            except Exception as exc:
                                errors.append(f"confirm failed: {cmd.raw} ({exc})")
                                tele.event("rejected", raw=cmd.raw, reason=f"confirm failed: {exc}")
                                continue
                        elif not live:
                            allowed = True
                        if not allowed:
                            errors.append(f"denied: {cmd.raw} ({verdict.reason or 'user declined'})")
                            tele.event("rejected", raw=cmd.raw, reason=verdict.reason or "user declined")
                            continue
                    out(f"live act: {cmd.raw}")
                    tele.event(
                        "timing",
                        turn=1,
                        index=idx,
                        command=cmd.raw,
                        extra={"verdict": "allow"},
                    )
                    res = await executor.execute(cmd, frame)
                    if res.error:
                        errors.append(f"{cmd.raw}: {res.error}")
                    else:
                        done.append(cmd.raw)
            return {"ok": not errors, "ran": done, "errors": errors}

        return {"ok": False, "error": f"unknown tool {name}"}

    async def _pump_events() -> None:
        user_buf = ""
        try:
            async for ev in backend.events():
                if stop_ev.is_set() or killswitch.stopped:
                    break
                if ev.kind == "audio_out":
                    player.push(ev.audio)
                elif ev.kind == "transcript_in":
                    if ev.final and ev.text.strip():
                        # Clear playback only on final transcript (not interim echo).
                        player.clear()
                        out(f"voice final: {ev.text.strip()!r}")
                        user_buf = ""
                    elif ev.text:
                        user_buf = ev.text
                elif ev.kind == "interrupted":
                    player.clear()
                elif ev.kind == "transcript_out":
                    if ev.final and ev.text.strip():
                        out(f"say: {ev.text.strip()!r}")
                elif ev.kind == "tool_call":
                    res = await _handle_tool(ev.call_id, ev.name, ev.args or {})
                    await backend.send_tool_result(ev.call_id, ev.name, res)
                elif ev.kind == "error":
                    out(f"live error: {ev.text}")
                elif ev.kind == "closed":
                    out(f"live closed: {ev.text or 'session ended'}")
                    break
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            out(f"live stopped: {exc}")
        finally:
            stop_ev.set()

    tasks = [
        asyncio.create_task(_pump_mic()),
        asyncio.create_task(_pump_frames()),
        asyncio.create_task(_pump_events()),
    ]
    try:
        while not stop_ev.is_set() and not killswitch.stopped:
            await asyncio.sleep(0.15)
    finally:
        stop_ev.set()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        player.close()
        try:
            await backend.close()
        except Exception:
            pass
    out("result: done after 0 turn(s), 0 command(s): live session ended")
    return 0
