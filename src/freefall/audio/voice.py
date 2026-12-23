"""Voice pipeline: audio chunks -> VAD -> partial + final STT ->
`addressed_to_agent` decision -> utterance callbacks.

Acting before the utterance ends: while speech is ongoing we transcribe the
audio so far every `partial_every_s`. As soon as a partial is judged
addressed to the agent with p >= `act_threshold`, `on_intent(partial)` fires
and the brain can start. The final transcript is delivered later through
`on_final` so the brain can correct course.
"""

from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import AsyncIterator, Awaitable, Callable

from ..decide import base as dq
from ..decide.base import Decider
from .early import EarlyTranscriber
from .stt import STT
from .utterance import clean_transcript
from .vad import EnergyVAD, is_human_speech, rms_dbfs

INTENT_COMPLETE = dq.Question(
    name="intent_complete",
    kind="predicate",
    instructions=(
        "This is a partial live transcript; the speaker may still be talking. Does it "
        "already contain a complete, actionable request (what to do and on what), so an "
        "assistant could start acting now without waiting for the rest?"
    ),
)


@dataclass
class VoiceEvent:
    kind: str  # partial | intent | final | ignored | stt_error
    text: str
    t: float  # seconds since pipeline start
    probability: float | None = None
    stt_ms: float = 0.0
    decide_ms: float = 0.0


class TranscriptionFailed(RuntimeError):
    """Speech was heard but could not be transcribed: not the same as silence
    or speech meant for someone else (public issue #166)."""


class VoiceDecisionFailed(RuntimeError):
    """The decider could not judge a final transcript and no request was accepted."""


def stt_failure_reason(exc: BaseException) -> str:
    """A short reason for a failed transcription: a status code or the kind of
    failure, never the provider's response text."""
    import httpx

    if isinstance(exc, httpx.TimeoutException):
        return "timed out"
    if isinstance(exc, httpx.ConnectError):
        return "no server answered"
    if isinstance(exc, httpx.TransportError):
        return "network error"
    text = str(exc)
    if m := re.search(r"\bHTTP (\d{3})\b", text):
        return f"HTTP {m.group(1)}"
    if "no API key" in text:
        return "no API key"
    return type(exc).__name__


@dataclass
class VoicePipeline:
    stt: STT
    decider: Decider | None
    partial_every_s: float = 1.0
    act_threshold: float = 0.7
    min_words_for_intent: int = 4
    # Transcribe the final in the VAD's hangover pause (audio/early.py).
    early: bool = False
    events: list[VoiceEvent] = field(default_factory=list)
    # Reasons of the final transcriptions that failed (stt_failure_reason).
    stt_failures: list[str] = field(default_factory=list)
    had_final_decision_failure: bool = field(default=False, init=False)
    on_intent: Callable[[str], Awaitable[None] | None] | None = None
    on_final: Callable[[str], Awaitable[None] | None] | None = None
    # Mic level feedback for companion UIs: dBFS of each chunk, throttled to
    # `level_every_s`. Nothing is emitted by default; the caller decides.
    on_level: Callable[[float], None] | None = None
    level_every_s: float = 0.12
    # Wake words: an utterance containing any of these is always treated as
    # addressed to the agent, whatever the decider says (the caller strips the
    # phrase and decides what the remainder means). Empty list = decider only.
    wake_words: list[str] = field(default_factory=list)
    # Continuous mode: every non-empty final goes to on_final raw — the
    # caller's wake-word/activation-window logic decides what is a command,
    # not the decider. Partials keep the usual gating (display only).
    finals_raw: bool = False
    # Optional spectral human-voice gate to drop utensil clanks, knocks and
    # fan hum locally before calling STT (saves API calls & avoids "00:00").
    speech_filter: bool = False

    def wake_hit(self, text: str) -> bool:
        """True when `text` contains one of the configured wake words
        (word-boundary match, case-insensitive)."""
        low = text.lower()
        for w in self.wake_words:
            w = w.lower().strip()
            if w and re.search(rf"(?<!\w){re.escape(w)}(?!\w)", low):
                return True
        return False

    async def _addressed(self, text: str, partial: bool = False) -> tuple[float | None, float]:
        """P(addressed to agent). For partials, batch `intent_complete` in the
        same call and return the smaller of the two probabilities, so we only
        act early once the request itself is already clear."""
        if self.decider is None:
            return 1.0, 0.0
        questions = [dq.addressed_to_agent()]
        if partial:
            questions.append(INTENT_COMPLETE)
        t0 = time.perf_counter()
        try:
            async with asyncio.timeout(5.0):
                answers = await self.decider.decide(questions, text=text)
            probs = [a.probability for a in answers if a.probability is not None]
            return (min(probs) if probs else None), (time.perf_counter() - t0) * 1000
        except Exception:
            return None, (time.perf_counter() - t0) * 1000

    async def _emit(self, cb, text: str) -> None:
        if cb is None:
            return
        r = cb(text)
        if asyncio.iscoroutine(r):
            await r

    async def run(self, chunks: AsyncIterator[tuple[bytes, int]]) -> list[VoiceEvent]:
        start = time.monotonic()
        vad: EnergyVAD | None = None
        last_partial = 0.0
        self.had_final_decision_failure = False
        self._fired = False
        pending: asyncio.Task | None = None
        pending_fired = False
        accept_partials = False
        early: EarlyTranscriber | None = None
        next_level = 0.0

        async def partial(pcm: bytes, rate: int) -> None:
            nonlocal pending_fired
            t0 = time.perf_counter()
            try:
                text = clean_transcript(await self.stt.transcribe(pcm, rate))
            except Exception:
                return
            if not accept_partials:
                return
            stt_ms = (time.perf_counter() - t0) * 1000
            ev = VoiceEvent("partial", text, time.monotonic() - start, stt_ms=stt_ms)
            self.events.append(ev)
            if self._fired:
                return
            words = len(text.split())
            wake = self.wake_hit(text)
            # A wake word is an explicit address: it needs neither the decider
            # nor a minimum request length ("hey ultron" alone activates).
            if words < (2 if wake else self.min_words_for_intent):
                return
            if wake:
                p, dms = 1.0, 0.0
            else:
                p, dms = await self._addressed(text, partial=True)
            if accept_partials and p is not None and p >= self.act_threshold and not self._fired:
                self._fired = True
                pending_fired = True
                self.events.append(VoiceEvent("intent", text, time.monotonic() - start, p, stt_ms, dms))
                await self._emit(self.on_intent, text)

        async def finish_utterance(pcm: bytes, rate: int) -> None:
            nonlocal pending, accept_partials, early
            # A recognizer or decider may still return a result when cancelled.
            accept_partials = False
            # Stop unpublished partials. An intent callback that already
            # started may need the final transcript before it can return.
            if pending is not None and not pending_fired:
                if pending.done():
                    await pending
                else:
                    pending.cancel()
                    await asyncio.gather(pending, return_exceptions=True)
                pending = None
            current, early = early, None
            await self._final(pcm, rate, start, current)
            self._fired = False

        try:
            async for pcm, rate in chunks:
                if vad is None:
                    vad = EnergyVAD(rate=rate)
                if self.on_level is not None:
                    now_l = time.monotonic()
                    if now_l >= next_level:
                        next_level = now_l + self.level_every_s
                        try:
                            self.on_level(rms_dbfs(pcm))
                        except Exception:
                            # A broken meter must never take the voice loop down.
                            self.on_level = None
                # Copy the utterance so far only when we can submit it.
                # In continuous (finals_raw) mode, partials are never acted on,
                # so skipping them avoids piling up redundant STT calls.
                partial_due = (
                    not self.finals_raw
                    and accept_partials
                    and (pending is None or pending.done())
                    and time.monotonic() - last_partial >= self.partial_every_s
                )
                fed = False
                for ev in vad.feed(pcm, emit_speech=partial_due):
                    if ev.kind == "start":
                        if self.early:
                            # Starts from the floor the VAD has learned, so a
                            # fan heard before the request is not taken for voice.
                            early = EarlyTranscriber(self.stt, rate, noise_db=vad.noise_db)
                        fed = True  # this chunk is the VAD's pre-roll, not the pause
                        accept_partials = True
                        last_partial = time.monotonic()
                        self._fired = False
                    elif ev.kind == "speech":
                        if early is not None and not fed:
                            early.feed(pcm, ev.pcm)
                            fed = True
                        last_partial = time.monotonic()
                        pending_fired = False
                        pending = asyncio.create_task(partial(ev.pcm, rate))
                    elif ev.kind == "end":
                        if early is not None and not fed:
                            early.feed(pcm, ev.pcm)
                            fed = True
                        await finish_utterance(ev.pcm, rate)
                if early is not None and not fed:
                    # No speech snapshot this chunk (none is copied between
                    # partials): the early run copies the utterance only when
                    # it starts.
                    early.feed(pcm, vad.utterance)
            if vad is not None:
                for ev in vad.flush():
                    await finish_utterance(ev.pcm, rate)
            if pending is not None:
                await pending
            return self.events
        finally:
            accept_partials = False
            if pending is not None:
                pending.cancel()
                await asyncio.gather(pending, return_exceptions=True)
            if early is not None:
                early.cancel()

    async def _final(self, pcm: bytes, rate: int, start: float, early: EarlyTranscriber | None = None) -> None:
        if self.speech_filter and not is_human_speech(pcm, rate):
            self.events.append(VoiceEvent("ignored", "", time.monotonic() - start))
            return
        t0 = time.perf_counter()
        try:
            text = await early.take() if early is not None else None
            if text is None:
                text = await self.stt.transcribe(pcm, rate)
            text = clean_transcript(text)
        except Exception as exc:
            reason = stt_failure_reason(exc)
            self.stt_failures.append(reason)
            self.events.append(VoiceEvent("stt_error", reason, time.monotonic() - start))
            return
        stt_ms = (time.perf_counter() - t0) * 1000
        if not text:
            return
        fired = self._fired
        if self.finals_raw:
            # Continuous mode: the caller decides, no decider round-trip.
            p, dms = 1.0, 0.0
        elif fired or self.wake_hit(text):
            # Already fired, or a wake word: explicitly addressed, no decider.
            p, dms = 1.0, 0.0
        else:
            p, dms = await self._addressed(text)
        # p is None only when a configured decider failed or gave no answer:
        # fail closed, so speech nobody judged as addressed never starts a task.
        if p is None:
            self.had_final_decision_failure = True
        kind = "final" if (p is not None and p >= 0.5) else "ignored"
        self.events.append(VoiceEvent(kind, text, time.monotonic() - start, p, stt_ms, dms))
        if kind == "final":
            if not self._fired:
                self._fired = True
                await self._emit(self.on_intent, text)
            await self._emit(self.on_final, text)
