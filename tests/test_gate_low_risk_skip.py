"""Item 25: low-risk decider skip rules in SafetyGate."""

import asyncio

import pytest

from brain_host import as_brain_host
from freefall.commands import Command
from freefall.decide.base import Answer
from freefall.safety.gate import SafetyGate


@pytest.fixture(autouse=True)
def _win_host(monkeypatch):
    as_brain_host(monkeypatch, "windows")


class _CountingDecider:
    name = "counting-decider"
    text_only = False

    def __init__(self) -> None:
        self.calls = 0

    async def decide(self, questions, *, text: str, images=()):
        self.calls += 1
        return [Answer(q.name, q.kind, score=0) for q in questions]


def _el_cmd(verb: str, name: str, role: str = "AXButton", text: str = "") -> Command:
    el = {"n": 1, "role": role, "title": name, "x": 100, "y": 100, "w": 80, "h": 30}
    args = {"n": 1, "element": el}
    if text:
        args["text"] = text
    raw = f'type #1 "{text}"' if verb == "el_type" else "press #1"
    return Command(verb=verb, args=args, raw=raw)


def _gate(dec):
    return SafetyGate(dec, live=False, platform="windows", low_risk_el_press=True)


def test_safe_el_press_skips_decider():
    dec = _CountingDecider()
    gate = _gate(dec)
    cmd = _el_cmd("el_press", "Play video")
    v = asyncio.run(gate.assess(cmd, context="Task: play video"))
    assert v.action == "allow"
    assert dec.calls == 0


def test_send_button_el_press_calls_decider():
    dec = _CountingDecider()
    gate = _gate(dec)
    cmd = _el_cmd("el_press", "Send")
    asyncio.run(gate.assess(cmd, context="Task: send message"))
    assert dec.calls == 1


def test_pixel_click_calls_decider():
    dec = _CountingDecider()
    gate = _gate(dec)
    cmd = Command(verb="click", args={"x": 457, "y": 742, "button": "left", "clicks": 1}, raw="click 457 742")
    asyncio.run(gate.assess(cmd, context="Task: click search bar"))
    assert dec.calls == 1


def test_plain_type_calls_decider():
    dec = _CountingDecider()
    gate = _gate(dec)
    cmd = Command(verb="type", args={"text": "hello"}, raw='type "hello"')
    asyncio.run(gate.assess(cmd, context="Task: type hello"))
    assert dec.calls == 1
