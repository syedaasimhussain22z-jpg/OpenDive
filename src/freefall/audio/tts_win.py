"""Non-blocking spoken short replies on Windows via SAPI.SpVoice (zero extra deps)."""

from __future__ import annotations

import queue
import re
import sys
import threading

_CLEAN_RE = re.compile(r'["`*_#>]+')
_DEBUG_RE = re.compile(r'\(p=[0-9.]+\)|\bstep_done\b', re.I)
_SVS_ASYNC = 1
_SVS_PURGE = 2
_MAX_SPEAK_CHARS = 140


def clean_reply_text(text: str) -> str:
    """Short, natural plain text suitable for TTS."""
    s = _DEBUG_RE.sub(" ", text or "")
    s = _CLEAN_RE.sub(" ", s)
    s = " ".join(s.split()).strip()
    if len(s) > _MAX_SPEAK_CHARS:
        cut = s[:_MAX_SPEAK_CHARS].rsplit(" ", 1)[0]
        s = (cut or s[:_MAX_SPEAK_CHARS]).rstrip(",;:") + "."
    return s


class WindowsSpeaker:
    """Single-thread SAPI.SpVoice speaker. Safe no-op if unavailable."""

    def __init__(self, rate: int = 1, volume: int = 90) -> None:
        self._rate = rate
        self._volume = volume
        self._q: queue.Queue[str | None] = queue.Queue()
        self._ready = threading.Event()
        self._available = False
        self._voice = None
        self._closed = False
        if sys.platform != "win32":
            self._ready.set()
            return
        self._thread = threading.Thread(target=self._run, name="freefall-tts", daemon=True)
        self._thread.start()
        self._ready.wait(timeout=2.0)

    @property
    def available(self) -> bool:
        return self._available

    def _run(self) -> None:
        try:
            import pythoncom
            import win32com.client

            pythoncom.CoInitialize()
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            voice.Rate = self._rate
            voice.Volume = self._volume
            self._voice = voice
            self._available = True
        except Exception:
            self._available = False
            self._ready.set()
            return

        self._ready.set()
        try:
            while True:
                item = self._q.get()
                if item is None:
                    break
                if item == "":
                    try:
                        self._voice.Speak("", _SVS_ASYNC | _SVS_PURGE)
                    except Exception:
                        pass
                    continue
                try:
                    self._voice.Speak(item, _SVS_ASYNC | _SVS_PURGE)
                except Exception:
                    pass
        finally:
            self._voice = None
            try:
                import pythoncom

                pythoncom.CoUninitialize()
            except Exception:
                pass

    def say(self, text: str) -> None:
        """Speak `text` immediately (replacing any prior queued reply)."""
        if self._closed or not self._available:
            return
        cleaned = clean_reply_text(text)
        if not cleaned:
            return
        self._q.put(cleaned)

    def stop(self) -> None:
        """Stop current speech immediately."""
        if self._closed or not self._available:
            return
        # Drain pending utterances and send purge signal
        while True:
            try:
                self._q.get_nowait()
            except queue.Empty:
                break
        self._q.put("")

    def close(self) -> None:
        """Shut down the background TTS thread cleanly."""
        if self._closed:
            return
        self._closed = True
        if not self._available:
            return
        try:
            self._q.put("")
            self._q.put(None)
            self._thread.join(timeout=1.5)
        except Exception:
            pass
