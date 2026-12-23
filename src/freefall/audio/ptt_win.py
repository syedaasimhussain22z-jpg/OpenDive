"""Global Push-to-Talk microphone capture on Windows (hold Ctrl+Space).

Uses `GetAsyncKeyState` (never swallows keys, never conflicts with
`WH_KEYBOARD_LL`). Releasing `Ctrl+Space` yields the complete PCM16 utterance
at once with zero VAD silence delay.
"""

from __future__ import annotations

import asyncio
import ctypes
import sys
import time
from typing import AsyncIterator, Callable

from .vad import rms_dbfs

VK_CONTROL = 0x11
VK_SPACE = 0x20
MIN_UTTERANCE_BYTES = 16000 * 2 * 200 // 1000  # 200 ms of 16 kHz PCM16 mono


def is_ptt_held() -> bool:
    """True when both Ctrl and Space are currently held down on Windows."""
    if sys.platform != "win32":
        return False
    u32 = ctypes.windll.user32
    return bool((u32.GetAsyncKeyState(VK_CONTROL) & 0x8000) and (u32.GetAsyncKeyState(VK_SPACE) & 0x8000))


def collect_ptt_utterance(
    chunks: list[tuple[bool, bytes]],
    min_bytes: int = MIN_UTTERANCE_BYTES,
) -> list[bytes]:
    """Pure state-machine helper for unit testing: given `(held, pcm)` pairs,
    returns the completed utterances emitted on release."""
    out: list[bytes] = []
    buf = bytearray()
    was_held = False
    for held, pcm in chunks:
        if held:
            if not was_held:
                buf.clear()
                was_held = True
            if pcm:
                buf.extend(pcm)
        elif was_held:
            was_held = False
            if len(buf) >= min_bytes:
                out.append(bytes(buf))
            buf.clear()
    return out


async def ptt_utterances(
    rate: int = 16000,
    chunk_ms: int = 50,
    *,
    on_level: Callable[[float], None] | None = None,
    on_state: Callable[[bool], None] | None = None,
) -> AsyncIterator[bytes]:
    """Async generator yielding complete PCM16 mono utterances whenever the
    user holds and releases `Ctrl+Space`."""
    if sys.platform != "win32":
        raise RuntimeError("push-to-talk hotkey requires Windows")
    import sounddevice as sd

    loop = asyncio.get_running_loop()
    q: asyncio.Queue[bytes] = asyncio.Queue(maxsize=200)
    blocksize = max(1, rate * chunk_ms // 1000)

    def _callback(indata, frames, _time_info, _status) -> None:
        raw = bytes(indata)
        try:
            loop.call_soon_threadsafe(q.put_nowait, raw)
        except Exception:
            pass

    buf = bytearray()
    was_held = False
    next_level = 0.0
    min_bytes = rate * 2 * 200 // 1000

    with sd.RawInputStream(
        samplerate=rate,
        channels=1,
        dtype="int16",
        blocksize=blocksize,
        callback=_callback,
    ):
        while True:
            try:
                async with asyncio.timeout(0.1):
                    pcm = await q.get()
            except TimeoutError:
                pcm = b""
            held = is_ptt_held()
            now = time.monotonic()
            if pcm and on_level is not None and now >= next_level:
                next_level = now + 0.12
                try:
                    on_level(rms_dbfs(pcm))
                except Exception:
                    on_level = None
            if held:
                if not was_held:
                    while not q.empty():
                        try:
                            q.get_nowait()
                        except asyncio.QueueEmpty:
                            break
                    buf.clear()
                    was_held = True
                    if on_state is not None:
                        on_state(True)
                    continue
                if pcm:
                    buf.extend(pcm)
            elif was_held:
                was_held = False
                if on_state is not None:
                    on_state(False)
                if len(buf) >= min_bytes:
                    utterance = bytes(buf)
                    buf.clear()
                    yield utterance
                else:
                    buf.clear()
