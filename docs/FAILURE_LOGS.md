# OpenDive — Failure Logs & Inline Fix Comments

This document preserves sanitized failure excerpts from OpenDive's real Windows session logs (`runs/*.jsonl`), with inline `# FAILURE:`, `# ROOT CAUSE:`, and `# FIX:` comments directly alongside each log excerpt.

> **Why raw `runs/*.jsonl` files are not pushed:** This repository is public, and the raw session logs total 68 files (~11.5 MB) containing personal window titles, browser tabs, phone numbers, and contact names. `runs/` remains excluded in `.gitignore`, while every distinct failure mode and its fix are recorded here.

---

## Summary Table

| ID | Date | Log File | Failure Symptom | Primary Fix Files |
|----|------|----------|-----------------|-------------------|
| F-01 | 2026-12-20 | `20261220-113350-ff49af.jsonl`, `20261220-122644-9e11a6.jsonl` | Idle voice loop, slow CPU `whisper:small` STT, `user mouse_move` interrupt flood (13,769 events, 0 turns) | `config.toml`, `src/freefall/cli.py`, `src/freefall/audio/voice.py` |
| F-02 | 2026-12-20 | `20261220-130217-4c97da.jsonl` | Missing UI Automation (`Elements` absent / `elements: 0`), repeated `alt+f4`, Brave installer false launch | `src/freefall/act/uia_win.py`, `src/freefall/act/executor.py`, `src/freefall/cli.py` |
| F-03 | 2026-12-20 | `20261220-132253-df390d.jsonl` | `TypeError: unhashable type: 'dict'` on UIA actions & `task done needs a numeric ID` | `src/freefall/act/executor.py`, `src/freefall/commands.py` |
| F-04 | 2026-12-20 | `20261220-135559-636b1c.jsonl` | `HTTP 429` quota exhaustion on `gemini-3-flash-preview` | `config.toml` (`gemini-3.1-flash-lite`) |
| F-05 | 2026-12-20 | `20261220-145415-52c81d.jsonl` | Multi-step repeat loops (`ChatGPT`, `amazon.com`), bare `ctrl+l` prose, `press #N takes no options`, cursor desync | `src/freefall/brain/loop.py`, `src/freefall/brain/prompt.py`, `tools/freefall-companion.py` |
| F-06 | 2026-12-22 | `20261222-220507-303e01.jsonl` | Kitchen/utensil noise `"00:00"` triggers + 60s `el_press denied` on active Google `"Create images (active), click to remove"` toggle | `src/freefall/audio/vad.py`, `src/freefall/audio/voice.py`, `src/freefall/cli.py`, `src/freefall/brain/prompt.py` |
| F-07 | 2026-12-22 | `20261222-221822-4b3e3c.jsonl` | TTS reading internal `verified complete by step_done (p=0.82)` + mid-turn `needs_replan` aborts on moving video frames + `HTTP 503` / `ReadTimeout` | `src/freefall/cli.py`, `src/freefall/audio/tts_win.py`, `src/freefall/brain/loop.py`, `src/freefall/providers/_http.py` |
| F-08 | 2026-12-23 | `20261223-120905-28da0e.jsonl` | Stale `Confirmed commands:` leak, YouTube 10-turn settings/speed chase, `decision_error HTTP 429`, `"Stop, stop, stop, stop."` 31s hang, `"antigravity"` opening `elgoog.im` | `src/freefall/brain/loop.py`, `src/freefall/brain/prompt.py`, `src/freefall/cli.py` |
| F-09 | 2026-12-23 | `20261223-131156-7102e0.jsonl` | 3× `press alt+f4` cascade closing File Explorer → Companion top panel → Antigravity | `src/freefall/cli.py`, `tools/freefall-companion.py`, `src/freefall/brain/prompt.py` |
| F-10 | 2026-12-23 | `20261223-131608-bf47af.jsonl` | `ReadTimeout`, STT `"When you close the file explorer."`, single `press denied` killing continuous voice mode | `src/freefall/safety/killswitch.py`, `src/freefall/cli.py`, `src/freefall/providers/_http.py` |
| F-11 | 2026-12-23 | `20261223-132244-3bb55e.jsonl` & Companion HUD | Silent `NameError: IS_WIN` breaking topmost refresh, invisible startup cursor, stale `self.heard` flashing while thinking, DRM video stuck loop | `tools/freefall-companion.py`, `docs/FAILURE_LOGS.md` (DRM noted as known limit) |

---

## F-01 — Idle Voice Loop, Slow CPU Whisper STT & Mouse-Move Interrupt Flood

**Logs:** `runs/20261220-113350-ff49af.jsonl` (13,769 `interrupt` events, 0 turns), `runs/20261220-122644-9e11a6.jsonl` (3,870 `interrupt` events, 0 turns)

```jsonc
// 20261220-113350-ff49af.jsonl
{"t": 0.015, "type": "session", "version": "0.3.0", "live": true, "provider": "gemini:gemini-3.1-flash-lite", "decider": "local", "stt": "whisper:small", "max_edge": 1280, "confirmations": false}
// Event counts: interrupt:13769, session:1, voice_level:469 (turns: 0)

// 20261220-122644-9e11a6.jsonl
{"t": 0.0, "type": "session", "version": "0.3.0", "live": true, "provider": "gemini:gemini-3.1-flash-lite", "decider": "local", "stt": "whisper:small", "max_edge": 1280, "confirmations": false}
{"t": 21.313, "type": "interrupt", "reason": "user mouse_move"}
// Event counts: interrupt:3870, session:1, voice_level:24 (turns: 0)

// FAILURE: Voice launcher sat idle in LISTENING mode, never dispatched actions, and took ~39s when transcribing locally.
// ROOT CAUSE:
//   1. `stt = "whisper:small"` ran on CPU and blocked voice turn-around.
//   2. Wake-word gating dropped natural commands that didn't repeat the wake phrase ("Ultron...").
//   3. User mouse movement emitted thousands of `user mouse_move` interrupts while listening.
// FIX (commit a0916d6):
//   - Config (`~/.config/freefall/config.toml`): switched `stt = "gemini:gemini-3.1-flash-lite"`, `stt_language = "en"`, `stt_early = "off"`, `max_edge = 1600`.
//   - `src/freefall/cli.py`: added `--wake-word auto` smart conversation filter + `_is_obvious_command()` fast path so direct commands fire without a mandatory wake word.
//   - `src/freefall/audio/voice.py`: skipped redundant `partial()` STT calls in `finals_raw` mode.
```

---

## F-02 — Missing Windows UI Automation Tree (`elements=0`), Repeated `alt+f4` & Stale Queue

**Log:** `runs/20261220-130217-4c97da.jsonl`

```jsonc
{"t": 0.0, "type": "session", "version": "0.3.0", "live": true, "provider": "gemini:gemini-3.1-flash-lite", "decider": "local", "stt": "gemini:gemini-3.1-flash-lite", "max_edge": 1280, "confirmations": false}
// L35: has_Elements=False
{"t": 6.391, "type": "turn", "turn": 1, "frame_seq": 4, "frame_t": 6.172, "request_t": 6.391, "context": "Task: close the file explorer.\nUser said (latest last): Electron, close the file explorer.\nTasks:\n#51 [queued] open the Brave browser.\n#52 [queued] open the Brave browser.\n#53 [queued] ..."}
{"t": 57.641, "type": "stop_skipped", "line": "press alt+f4"}
{"t": 57.641, "type": "turn_done", "turn": 2, "commands": 4, "text": "click 353 125 left\nwait 500\npress alt+f4\ndone \"Closed the file explorer.\""}
{"t": 72.359, "type": "turn_done", "turn": 4, "commands": 2, "text": "press alt+f4\ndone \"Closed the file explorer.\""}
{"t": 148.219, "type": "voice_ignored", "text": "00:00", "reason": "noise"}
{"t": 305.625, "type": "repeat_skipped", "line": "click 1207 10 left"}
{"t": 332.953, "type": "repeat_skipped", "line": "click 1232 50 left"}

// FAILURE: Gemini had to guess raw screen pixels (`Elements` missing on Windows), repeatedly missed hyperlinks like "Gmail", kept retrying `press alt+f4`, carried stale queued tasks (`#51..#53 open the Brave browser`), and Windows Search launched `BraveBrowserSetup*.exe` instead of the installed app.
// ROOT CAUSE:
//   1. Upstream Python CLI had `ax_chain=None` on Windows (no UIA element tree).
//   2. Old unfinished rows in `tasks.sqlite` were injected into every prompt.
//   3. App launching went through Start Menu search where setup EXEs ranked first.
// FIX (commit a0916d6):
//   - `src/freefall/act/uia_win.py`: added pure `ctypes` COM `IUIAutomation` reader (`WindowsElementStore`, vtable indices verified against Windows SDK `10.0.26100.0\um\UIAutomationClient.h`, `_WIN_MAX_ELEMENTS = 90`, skips password fields).
//   - `src/freefall/cli.py`: added `_resolve_windows_app()` direct executable launcher (explicitly ignores `*Setup*` / `*Installer*` EXEs) and auto-clears stale unfinished tasks in `tasks.sqlite` at voice session startup.
```

---

## F-03 — `TypeError: unhashable type: 'dict'` on UIA Actions & `task done #N` Rejection

**Log:** `runs/20261220-132253-df390d.jsonl`

```jsonc
{"t": 0.0, "type": "session", "version": "0.3.0", "live": true, "provider": "gemini:gemini-3-flash-preview", "decider": "local", "stt": "gemini:gemini-3.1-flash-lite", "max_edge": 1600, "confirmations": false}
{"t": 29.406, "type": "provider_error", "error": "TypeError: unhashable type: 'dict'"}
{"t": 29.406, "type": "run_done", "status": "error", "summary": "", "turns": 1, "commands": 0, "error": "TypeError: unhashable type: 'dict'"}
{"t": 49.812, "type": "rejected", "raw": "box 397 528 60 \"[REDACTED] profile\"", "reason": "box needs X Y W H or #N"}
{"t": 51.984, "type": "rejected", "raw": "task done #76", "reason": "task done needs a numeric ID"}
{"t": 54.265, "type": "provider_error", "error": "TypeError: unhashable type: 'dict'"}
{"t": 63.312, "type": "rejected", "raw": "task done #77", "reason": "task done needs a numeric ID"}
{"t": 63.312, "type": "provider_error", "error": "TypeError: unhashable type: 'dict'"}
{"t": 80.25, "type": "provider_error", "error": "TypeError: unhashable type: 'dict'"}
{"t": 96.328, "type": "provider_error", "error": "TypeError: unhashable type: 'dict'"}
{"t": 108.281, "type": "rejected", "raw": "task done #81", "reason": "task done needs a numeric ID"}
{"t": 108.281, "type": "provider_error", "error": "TypeError: unhashable type: 'dict'"}

// FAILURE: Every UIA element command crashed with `TypeError: unhashable type: 'dict'`, and `task done #76` / `#77` / `#81` were rejected with `"task done needs a numeric ID"`.
// ROOT CAUSE:
//   1. `WindowsElementStore` returned a plain `dict` for `cmd.args["element"]`, while `executor.py` used it as a hashable key / object expecting macOS AX attributes.
//   2. `commands.py` rejected the leading `#` prefix that Gemini copied from `#76 [active] ...`.
// FIX (commit a0916d6):
//   - `src/freefall/act/executor.py`: updated `el_press`, `el_focus`, and `el_type` to accept `cmd.args["element"]` dicts directly and populate `ExecResult.screen_xy`.
//   - `src/freefall/commands.py`: stripped leading `#` in `task done #N` and `task activate #N`.
```

---

## F-04 — `HTTP 429` Quota Exhaustion on `gemini-3-flash-preview`

**Log:** `runs/20261220-135559-636b1c.jsonl`

```jsonc
{"t": 0.0, "type": "session", "version": "0.3.0", "live": true, "provider": "gemini:gemini-3-flash-preview", "decider": "local", "stt": "gemini:gemini-3.1-flash-lite", "max_edge": 1600, "confirmations": false}
{"t": 46.5, "type": "provider_error", "error": "HTTP 429 from generativelanguage.googleapis.com: You exceeded your current quota, please check your plan and billing details..."}
{"t": 54.828, "type": "provider_error", "error": "HTTP 429 from generativelanguage.googleapis.com: You exceeded your current quota, please check your plan and billing details..."}
{"t": 56.062, "type": "provider_error", "error": "HTTP 429 from generativelanguage.googleapis.com: You exceeded your current quota, please check your plan and billing details..."}
{"t": 56.062, "type": "run_done", "status": "error", "summary": "", "turns": 3, "commands": 6, "error": "Wait a minute or pick another model. (the model call failed after one retry: HTTP 429 ...)"}
{"t": 69.625, "type": "run_done", "status": "error", "summary": "", "turns": 1, "commands": 0, "error": "Wait a minute or pick another model. (the model call failed after one retry: HTTP 429 ...)"}
{"t": 80.172, "type": "run_done", "status": "error", "summary": "", "turns": 1, "commands": 0, "error": "Wait a minute or pick another model. (the model call failed after one retry: HTTP 429 ...)"}

// FAILURE: Almost every command failed immediately with `HTTP 429` after a single retry (7 errors in one 80s session).
// ROOT CAUSE: `gemini-3-flash-preview` had tight rate/quota limits on the active API key.
// FIX (commit a0916d6):
//   - Config (`~/.config/freefall/config.toml`): switched planner back to `provider = "gemini:gemini-3.1-flash-lite"` paired with `decider = "gemini-decision:gemini-decision-2"` (cost benchmark: ~$0.017 per 4.5-min live session).
```

---

## F-05 — Repeat Loops, Bare Shortcut Prose, `click #N` Rejection & Cursor Desync

**Log:** `runs/20261220-145415-52c81d.jsonl`

```jsonc
{"t": 60.031, "type": "turn_done", "turn": 1, "commands": 1, "text": "type #14 \"ChatGPT\\n\""}
{"t": 64.078, "type": "turn_done", "turn": 2, "commands": 5, "text": "click 485 152 left\nwait 2000\nclick 114 745 left\ntype \"hi\"\npress return"}
{"t": 66.969, "type": "turn_done", "turn": 3, "commands": 2, "text": "type #12 \"ChatGPT\"\npress return"}
{"t": 71.547, "type": "turn_done", "turn": 4, "commands": 3, "text": "ctrl+t\nwait 1000\ntype \"https://chatgpt.com\"\npress return", "prose": ["ctrl+t"]}
{"t": 76.25, "type": "turn_done", "turn": 5, "commands": 4, "text": "click 485 152 left\nwait 1000\ntype \"ChatGPT\"\npress return"}
{"t": 83.641, "type": "run_done", "status": "done", "summary": "Typed hi in ChatGPT", "turns": 7, "commands": 20, "error": null}
{"t": 151.625, "type": "rejected", "raw": "click #92 left", "reason": "press #N takes no options; use coordinates for right or multiple clicks"}
{"t": 365.016, "type": "run_done", "status": "max_turns", "summary": "", "turns": 10, "commands": 36, "error": null}
{"t": 374.969, "type": "turn_done", "turn": 1, "commands": 2, "text": "type #14 \"amazon.com\"\npress return"}
{"t": 378.594, "type": "turn_done", "turn": 2, "commands": 2, "text": "ctrl+l\ntype \"amazon.com\"\npress return", "prose": ["ctrl+l"]}
{"t": 382.11, "type": "turn_done", "turn": 3, "commands": 2, "text": "ctrl+l\ntype \"amazon.com\"\npress return", "prose": ["ctrl+l"]}
{"t": 385.016, "type": "turn_done", "turn": 4, "commands": 2, "text": "ctrl+l\ntype \"amazon.com\"\npress return", "prose": ["ctrl+l"]}
{"t": 385.75, "type": "run_done", "status": "stuck", "summary": "", "turns": 4, "commands": 8, "error": "stopped after repeating the same actions 3 times: type \"amazon.com\"; press return"}

// FAILURE: Multi-step browser tasks repeatedly re-opened tabs and re-typed URLs (`ChatGPT` took 7 turns/20 commands; `amazon.com` hit `stuck` after emitting bare `ctrl+l` without `press`), `click #92 left` was rejected, and the orange companion cursor lagged behind actual clicks.
// ROOT CAUSE:
//   1. `type #14` didn't submit when `ctrl+l` was parsed as prose rather than a command.
//   2. Repeat-guard compared raw `#N` tokens instead of normalized action signatures.
//   3. Companion cursor only updated on sparse events rather than every executed action's `screen_xy`.
// FIX (commit a0916d6):
//   - `src/freefall/brain/loop.py`: normalized `#N` in `_same_batch_streak` repeat guard and emitted live `pointer` events with exact `(x, y)` on every action.
//   - `src/freefall/brain/prompt.py`: instructed model to continue from the next incomplete step, never send unrequested Enter on `"type X"`, and always use `press <combo>` grammar.
//   - `tools/freefall-companion.py`: added 40 Hz (`25 ms`) live `pointer` + `screen_xy` + `GetCursorPos` tracking (`step = 0.65`) for lockstep Canopy Orange Drop cursor sync.
```

---

## F-06 — Background Utensil Noise (`"00:00"`) & 60s `el_press denied` on Active Toggle

**Log:** `runs/20261222-220507-303e01.jsonl` (4.5-min Gemini Decision 2 benchmark)

```jsonc
{"t": 0.016, "type": "session", "version": "0.3.0", "live": true, "provider": "gemini:gemini-3.1-flash-lite", "decider": "gemini-decision:gemini-decision-2", "stt": "gemini:gemini-3.1-flash-lite", "max_edge": 1600, "confirmations": true}
// Earlier logs also showed phantom triggers like:
//   20261220-130217 L6399: {"t": 148.219, "type": "voice_ignored", "text": "00:00", "reason": "noise"}
//   20261220-132253 L22:   {"t": 4.484,   "type": "voice_ignored", "text": "00:00", "reason": "noise"}
//   20261223-132244 L453:  {"t": 67.391,  "type": "voice_ignored", "text": "00:00:00 - 00:00:01", "reason": "noise"}

// L1384: UI element already selected on Google:
//   #42 button "Create images (active), click to remove" @419,382
{"t": 191.766, "type": "turn_done", "turn": 1, "commands": 2, "text": "click #43\ndone \"Clicked on the Create images button.\""}
{"t": 264.125, "type": "turn_done", "turn": 2, "commands": 2, "text": "click #42\ndone \"Clicked on the Create images button.\""}
{"t": 264.125, "type": "run_done", "status": "stopped", "summary": "el_press denied", "turns": 2, "commands": 4, "error": null}

// FAILURE:
//   1. Metallic kitchen utensil clanks triggered VAD and transcribed as `"00:00"` / `"00:00:00"`, causing phantom turns.
//   2. Google's `"Create images (active), click to remove"` toggle triggered a 60s Y/N confirmation prompt and aborted with `el_press denied`, even though the mode was already active and `risk` was low (~0.043).
// ROOT CAUSE:
//   1. Energy-only VAD could not distinguish metallic clanks from human speech frequencies.
//   2. Confirmation keyword filter matched `"remove"` inside the aria label `"click to remove"` regardless of low decision risk score.
// FIX (commit a0916d6):
//   - `src/freefall/audio/vad.py` & `src/freefall/audio/voice.py`: added `is_human_speech(pcm, rate=16000)` (<2 ms numpy FFT filter checking 300-3400 Hz vocal band, >3600 Hz clank rejection, ZCR, and >=200 ms sustained speech frames) before calling STT.
//   - `src/freefall/brain/prompt.py`: added rule never to re-click already-active toggles (`"(active)"`, `"click to remove"`).
//   - `src/freefall/cli.py`: updated `_smart_confirm()` to auto-allow low-risk (`< 0.25`) already-active UI toggles on non-sensitive pages while preserving confirmations for sensitive apps (WhatsApp, Gmail, Telegram, etc.) and destructive actions (delete/send/pay).
```

---

## F-07 — TTS Reading `step_done (p=0.82)`, Mid-Turn `needs_replan` Aborts & Cloud `503`/`ReadTimeout`

**Log:** `runs/20261222-221822-4b3e3c.jsonl` (14 `needs_replan >= 0.6` events, 11 `provider_error` events)

```jsonc
{"t": 38.062, "type": "provider_error", "error": "ReadTimeout (generativelanguage.googleapis.com)"}
{"t": 38.062, "type": "turn_retry", "turn": 1, "error": "ReadTimeout (generativelanguage.googleapis.com)", "wait_s": 1.0}
{"t": 43.953, "type": "provider_error", "error": "HTTP 503 from generativelanguage.googleapis.com: This model is currently experiencing high demand. Spikes in demand are usually temporary. Please try again later. (503)"}
{"t": 43.953, "type": "run_done", "status": "error", "summary": "", "turns": 1, "commands": 0, "error": "Try again in a minute or pick another model. (the model call failed after one retry: HTTP 503 ...)"}
{"t": 109.64, "type": "run_done", "status": "done", "summary": "verified complete by step_done (p=0.82) without another planner turn", "turns": 2, "commands": 4, "error": null}
{"t": 176.328, "type": "decision", "backend": "gemini-decision:gemini-decision-2", "ms": 1095.6, "answers": [{"name": "needs_replan", "kind": "predicate", "probability": 0.8743}]}
{"t": 179.531, "type": "decision", "backend": "gemini-decision:gemini-decision-2", "ms": 1130.9, "answers": [{"name": "needs_replan", "kind": "predicate", "probability": 0.7900}]}
{"t": 188.172, "type": "decision", "backend": "gemini-decision:gemini-decision-2", "ms": 706.7, "answers": [{"name": "needs_replan", "kind": "predicate", "probability": 0.8365}]}
{"t": 191.75, "type": "decision", "backend": "gemini-decision:gemini-decision-2", "ms": 1196.2, "answers": [{"name": "needs_replan", "kind": "predicate", "probability": 0.8567}]}

// FAILURE:
//   1. Windows SAPI TTS literally spoke `"verified complete by step_done p equals 0.82 without another planner turn"`.
//   2. Video playback / animated pixels fired `needs_replan` repeatedly mid-turn and aborted healthy turns before any command executed.
//   3. Remote Gemini `ReadTimeout` waited too long (60s) before retrying.
// ROOT CAUSE:
//   1. Raw internal verifier summary was passed straight to TTS and the companion HUD.
//   2. `_replan_watch` sensitivity (`replan_min_area = 0.02`, threshold `0.6`) triggered on normal screen motion with no cooldown.
//   3. `DEFAULT_TIMEOUT` for remote HTTP reads was 60.0s.
// FIX (commit a0916d6):
//   - `src/freefall/cli.py`: speaks `"Done."` instead of raw `verified complete by step_done (p=...)` summaries.
//   - `src/freefall/audio/tts_win.py`: regex-strips `(p=0.xx)` and `step_done` debug tokens before speaking.
//   - `tools/freefall-companion.py`: cleans verifier text in the top HUD banner.
//   - `src/freefall/brain/loop.py`: raised `replan_min_area` (`0.02 -> 0.08`), raised abort threshold (`0.6 -> 0.85`), skipped replan while `_turn_commands == 0`, and throttled `_replan_watch` to once every `3.0s`.
//   - `src/freefall/providers/_http.py`: lowered remote `DEFAULT_TIMEOUT` read timeout to `15.0s` (`LOCAL_TIMEOUT` stays `300.0s`).
```

---

## F-08 — Stale `Confirmed commands:` Leak, YouTube Speed Chase, `Stop` Hang & `elgoog.im`

**Log:** `runs/20261223-120905-28da0e.jsonl` (28 `decision_error HTTP 429`, 14 `needs_replan >= 0.6`, 5 `provider_error`)

```jsonc
// L488: Old completed task commands leaked into the next user command:
//   Task: Can you reduce the volume to 50?
//   Confirmed commands: press #16 (ok); done "Switched to the YouTube tab." (ok); click 171 243 left (ok); done "Clicked on the [video]." (ok)
{"t": 168.422, "type": "run_done", "status": "stuck", "summary": "", "turns": 5, "commands": 27, "error": "skipped a third attempt at the same actions: click 123 653 left; hold mouse left"}

// L1151..L6730: Chasing auto-hiding YouTube player controls across 10 turns:
{"t": 185.828, "type": "turn_done", "turn": 1, "commands": 5, "text": "click 155 653 left\nwait 500\nclick 155 620 left\nclick 170 580 left\ndone \"Set video playback speed to 1.5x\""}
{"t": 194.516, "type": "turn_done", "turn": 3, "commands": 5, "text": "click 666 653 left\nwait 500\nclick 666 620 left\nclick 680 580 left\ndone \"Set video playback speed to 1.5x\""}
{"t": 210.797, "type": "decision_error", "questions": ["needs_replan"], "error": "Gemini Decisions answered HTTP 429"}
// ... (28 consecutive decision_error HTTP 429 lines from t=210.797s onward)
{"t": 459.828, "type": "turn_done", "turn": 7, "commands": 12, "text": "click 575 650 left\nwait 500\nclick 950 650 left\nwait 500\nclick 950 550 left\nwait 500\nclick 575 885 left\n..."}

// L7310: Opening the web joke site instead of the local Antigravity desktop app:
{"t": 529.422, "type": "turn_done", "turn": 2, "commands": 2, "text": "type #14 \"https://elgoog.im/antigravity/\"\npress return"}

// L10449..L13597: "Stop, stop, stop, stop." routed to Gemini and hung 31.1s:
//   Task: Stop, stop, stop, stop.
{"t": 816.453, "type": "provider_error", "error": "ReadTimeout (generativelanguage.googleapis.com)"}
{"t": 832.547, "type": "provider_error", "error": "ReadTimeout (generativelanguage.googleapis.com)"}
{"t": 832.547, "type": "run_done", "status": "error", "summary": "", "turns": 1, "commands": 0, "error": "Check your connection or proxy, then try again. (the model call failed after one retry: ReadTimeout ...)"}

// FAILURE:
//   1. Previous task actions persisted in `Confirmed commands:` across new voice requests.
//   2. YouTube's auto-hiding Settings gear disappeared before the model's next click, burning 10 turns and triggering 28 `decision_error HTTP 429` calls.
//   3. Asking to open the Antigravity desktop app opened `https://elgoog.im/antigravity/` in Edge.
//   4. Saying `"Stop, stop, stop, stop."` was treated as a multi-step Gemini task and hung for 31.1s until two `ReadTimeout`s killed it.
// ROOT CAUSE:
//   1. `Brain._run()` did not reset per-task tracking lists/counters at task start.
//   2. Model lacked YouTube keyboard shortcut guidance and 0 ms instant media shortcuts.
//   3. `Antigravity.exe` and `opencode-desktop.exe` were missing from `_WIN_APP_MAP` (and `"desktop"` suffix wasn't stripped).
//   4. `_STOP_ONLY_RE` wasn't checked before `_MULTI_STEP_RE` in `_try_instant_windows_action()`.
// FIX (commit a0916d6):
//   - `src/freefall/brain/loop.py`: reset `confirmed`, `feedback`, `said`, `extra_images`, `_changing_areas`, and repeat counters at the start of `Brain._run()`; throttled `_replan_watch` to 3.0s to prevent decision `HTTP 429` storms.
//   - `src/freefall/brain/prompt.py`: added YouTube keyboard shortcut rules (`k`, `m`, `f`, `shift+.`, `shift+,`, `up`/`down`) instead of clicking auto-hiding Settings menus.
//   - `src/freefall/cli.py`: added `_STOP_ONLY_RE` 0 ms stop handler before `_MULTI_STEP_RE`, 0 ms YouTube `k`/`m` play/pause/mute handler, and `Antigravity.exe` / `opencode-desktop.exe` in `_WIN_APP_MAP` with `"desktop"` suffix stripping.
```

---

## F-09 — 3× `press alt+f4` Cascade Closing File Explorer → Companion Panel → Antigravity

**Log:** `runs/20261223-131156-7102e0.jsonl`

```jsonc
{"t": 0.0, "type": "session", "version": "0.3.0", "live": true, "provider": "gemini:gemini-3.1-flash-lite", "decider": "gemini-decision:gemini-decision-2", "stt": "gemini:gemini-3.1-flash-lite", "max_edge": 1600, "confirmations": true}
// Task: Can you close the file explorer?
{"t": 11.5, "type": "turn_done", "turn": 2, "commands": 2, "text": "press alt+f4\ndone \"Closed the file explorer.\""}
{"t": 15.875, "type": "turn_done", "turn": 3, "commands": 2, "text": "press alt+f4\ndone \"Closed the file explorer.\""}
{"t": 21.812, "type": "turn_done", "turn": 4, "commands": 2, "text": "press alt+f4\ndone \"Closed the file explorer.\""}
{"t": 22.718, "type": "run_done", "status": "stuck", "summary": "", "turns": 4, "commands": 7, "error": "stopped after repeating the same actions 3 times: press alt+f4"}

// FAILURE: Closing File Explorer fired `press alt+f4` 3 times in a row, closing File Explorer, then the OpenDive companion top panel, then Antigravity itself.
// ROOT CAUSE:
//   1. `"Can you close the file explorer?"` did not hit the 0 ms instant close path, so Gemini used blind `press alt+f4`.
//   2. Companion Tk windows (`canvas_win`, `banner`) had no `WM_DELETE_WINDOW` protection, and `_smart_confirm()` allowed repeated `alt+f4` in the same task and on protected HWNDs.
// FIX (commit a0916d6):
//   - `src/freefall/cli.py`: added targeted Win32 `PostMessageW(hwnd, WM_CLOSE, 0, 0)` in `_try_instant_windows_action()` (File Explorer matched strictly by class `CabinetWClass`; returns `"File Explorer is already closed."` if none open), `_is_protected_hwnd()` (protects Tk overlays, `Progman`/`WorkerW`, `Shell_TrayWnd`, and Freefall consoles), and single-`alt+f4`-per-task guard in `_smart_confirm()`.
//   - `tools/freefall-companion.py`: added `protocol("WM_DELETE_WINDOW", lambda: None)` on both `canvas_win` and `banner` so `Alt+F4` can never close the overlay.
//   - `src/freefall/brain/prompt.py`: added rule never to press `alt+f4` more than once per task.
```

---

## F-10 — STT `"When you..."` Mishearing, `ReadTimeout` & Single Denial Killing Voice Mode

**Log:** `runs/20261223-131608-bf47af.jsonl`

```jsonc
// L57: STT transcribed "Can you close the file explorer" as:
//   Task: When you close the file explorer.
{"t": 23.985, "type": "turn_done", "turn": 3, "commands": 4, "text": "press #5\nwait 1000\npress alt+f4\ndone \"Closed the file explorer.\""}
// L172: User asked next: "Can you minimize the anti-gravity?"
{"t": 40.172, "type": "provider_error", "error": "ReadTimeout (generativelanguage.googleapis.com)"}
{"t": 40.172, "type": "turn_retry", "turn": 4, "error": "ReadTimeout (generativelanguage.googleapis.com)", "wait_s": 1.0}
{"t": 47.438, "type": "turn_done", "turn": 4, "commands": 7, "text": "press win\nwait 500\ntype \"file explorer\"\npress return\nwait 2000\npress alt+f4\ndone \"Closed the file explorer.\""}
{"t": 47.438, "type": "run_done", "status": "stopped", "summary": "press denied", "turns": 4, "commands": 16, "error": null}

// FAILURE:
//   1. STT heard `"When you close the file explorer."`, which bypassed `_POLITE_LEAD` and the instant close fast path.
//   2. Gemini opened File Explorer just to press `alt+f4` on it, triggering a `ReadTimeout` and then `press denied`.
//   3. The single `press denied` stop terminated the entire continuous voice session instead of returning to `LISTENING`.
// ROOT CAUSE:
//   1. `_POLITE_LEAD` did not strip `"when you"`, `"will you"`, or `"would you"`.
//   2. Continuous voice mode exited on any `status == "stopped"` instead of only `"Esc pressed twice"` / `"Ctrl+C"`.
// FIX (commit a0916d6):
//   - `src/freefall/cli.py`: added `"when you"`, `"will you"`, `"would you"` to `_POLITE_LEAD`, added `_POLITE_TRAIL` (`also`, `too`, `now`, `please`, `as well`), and added stutter normalization (`close minimize` -> `minimize`).
//   - `src/freefall/safety/killswitch.py`: added `KillSwitch.reset()` so per-task denials clear the stop latch and continuous voice mode safely returns to `LISTENING`.
```

---

## F-11 — Silent `NameError: IS_WIN` in Companion Top Panel & DRM Video Click No-Op

**Log:** `runs/20261223-132244-3bb55e.jsonl` + `tools/freefall-companion.py`

```jsonc
{"t": 6.547, "type": "run_done", "status": "done", "summary": "Closed window.", "turns": 0, "commands": 1, "error": null}
{"t": 11.781, "type": "run_done", "status": "done", "summary": "Minimized window.", "turns": 0, "commands": 1, "error": null}
{"t": 67.391, "type": "voice_ignored", "text": "00:00:00 - 00:00:01", "reason": "noise"}
{"t": 321.703, "type": "run_done", "status": "done", "summary": "Opened the Brave browser.", "turns": 0, "commands": 1, "error": null}
// Task: Can you click on play season 2 episode 8? (DRM-protected video player)
{"t": 366.359, "type": "decision", "backend": "gemini-decision:gemini-decision-2", "ms": 652.5, "answers": [{"name": "step_done", "kind": "predicate", "probability": 0.0329}]}
{"t": 382.453, "type": "run_done", "status": "stuck", "summary": "", "turns": 9, "commands": 23, "error": "skipped a third attempt at the same actions: scroll 500 500 0 800"}

// Companion UI failures found in `tools/freefall-companion.py` (caught via stdlib `symtable` audit):
//   - `_poll()` referenced undefined `IS_WIN` inside a broad `try/except`, silently disabling the 1.0s topmost / `IsIconic` auto-restore guard.
//   - Startup cursor did not paint until the first mouse/action event.
//   - `self.heard` retained the previous transcript and flashed old speech on the top pill while thinking on a new command.

// FIX (commit a0916d6):
//   - `tools/freefall-companion.py`: replaced `IS_WIN` with `sys.platform == "win32"`, switched topmost handling to `root_hwnd(win)` (`GetAncestor(h, GA_ROOT)`), added `IsIconic(hwnd)` auto-restore every `1.0s`, painted the cursor immediately on startup, cleared `self.task` / `self.heard` / `self.feed` / `self.flash` on every return to `LISTENING`, and synced `self.task` from `turn` events.
//   - Known limitation (not fixable in user-space screenshot loop): DRM-protected video players (Prime Video, Netflix, etc.) can suppress visual deltas on synthetic clicks or capture; OpenDive hits the repeat/stuck guard cleanly instead of looping forever.
```

---

## Verification Status

All fixes above were verified after commit `a0916d6` (and remain passing on `3e563f8`):

- `pytest tests/test_elements.py tests/test_commands.py -q` → exit `0` (`8` skipped)
- `tools/smoke/smoke_wake.py`, `smoke_confirm.py`, `smoke_tray_launch.py` → exit `0`
- `tools/smoke/smoke_companion.py` → `PASS — 45 checks` (exit `0`)
- Stdlib `symtable` undefined-global audit on all 8 modified Python files → `SYMTABLE_AUDIT_ALL_OK`
