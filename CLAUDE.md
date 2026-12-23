# CLAUDE.md — OpenDive (Windows Freefall Fork)

## 1. Project Overview
**OpenDive** is a customized Windows desktop voice + screen automation fork of **Freefall v0.3.0** (MIT license, open-source alternative to OpenAI Skydive).

- **Active workspace:** `C:\Users\Admin\Documents\Default Project\freefall`
- **GitHub `origin`:** `https://github.com/syedaasimhussain22z-jpg/OpenDive.git` (branch `main`, pushed at commit `a0916d6`)
- **Upstream base (`upstream`):** `https://github.com/walidboulanouar/freefall.git`
- **User config:** `C:\Users\Admin\.config\freefall\config.toml`
- **API key location:** `GEMINI_API_KEY` stored in Windows user env (`HKCU:\Environment`). Load it in PowerShell with:
  ```powershell
  $env:GEMINI_API_KEY = (Get-ItemProperty 'HKCU:\Environment' -Name GEMINI_API_KEY -ErrorAction SilentlyContinue).GEMINI_API_KEY
  ```
- **Desktop launchers:** `C:\Users\Admin\Documents\Default Project\freefall-voice.cmd`, `freefall-ptt.cmd` (Push-to-Talk `Ctrl+Space`), and `freefall-live.cmd` (Full-Duplex Live Voice)
- **Session logs:** `runs/*.jsonl` (gitignored)

---

## 2. Hard Rules & Constraints
- **Never modify** `C:\Users\Admin\.gemini\antigravity\scratch\freefall` (read-only reference copy).
- **Never load/run Ollama models** or stop/touch `D:\Basalt` / `serve.server` (the GPU is reserved).
- **Never commit secrets or personal data:** `.env`, `config.toml`, `runs/`, `.venv/`, `*.sqlite`, and `tools/smoke/*.wav` are excluded in `.gitignore`.
- **Shell:** Windows PowerShell 5.1 (do not use bash `&&`/`||`, `head`/`tail`, or `grep`).
- **Always restart the companion / voice launcher** after editing Python files so changes take effect.
- **Keep safety intact:** Do not weaken confirmation checks for sensitive apps (WhatsApp, Telegram, Gmail, Outlook, Slack, Discord, social apps) or sensitive actions (delete, send, email, pay, buy, password, shell).

---

## 3. Architecture & Where Inputs/Design Came From

### Active Config (`config.toml`)
- **Planner (System 2):** `provider = "gemini:gemini-3.1-flash-lite"` (chosen over `gemini-3-flash-preview` to avoid free-tier `HTTP 429` limits)
- **Decider (System 1):** `decider = "gemini-decision:gemini-decision-2"` (`risk_timeout_s = 3.5`)
- **Speech-to-Text (STT):** `stt = "gemini:gemini-3.1-flash-lite"`, `stt_language = "en"`, `stt_early = "off"` (replaced ~39s CPU Whisper bottleneck)
- **Vision & Safety:** `max_edge = 1600`, `confirmations = true`, `drive_allowed = true`

### Design & Reference Inputs
- **Upstream Freefall core (`walidboulanouar/freefall`):** Brain loop, command grammar, safety gate, telemetry, and Python CLI. Upstream's Rust Windows client disables `--mode drive`, so all Windows live automation was built inside the Python CLI (`src/freefall/cli.py`).
- **macOS Freefall UI (`Theme.swift` / `BuddyViews.swift`):** Reference for the Canopy Orange Drop cursor, double click ripples, comet trail, and sleek Glass Pill top HUD in `tools/freefall-companion.py`.
- **Windows SDK (`10.0.26100.0\um\UIAutomationClient.h`):** Source of exact COM vtable indices and property IDs used in `src/freefall/act/uia_win.py` (zero extra deps, pure `ctypes`).
- **Live session cost (~4.5 min benchmark in `runs/20261222-220507-303e01.jsonl`):**
  - Planner (`gemini-3.1-flash-lite`, 16 turns, 48,555 in / 201 out): `~$0.0124`
  - Decider (`gemini-decision-2`, 21 calls, avg 953 ms, 0 out): `~$0.0042`
  - STT (`gemini-3.1-flash-lite`, ~5 short clips): `~$0.0005`
  - **Total:** `~$0.017` per session (~580 similar sessions per `$10` monthly credit)

---

## 4. What We Built & Fixed (File-by-File Map)

### New Windows Modules
- `src/freefall/act/uia_win.py` — Pure `ctypes` COM `IUIAutomation` reader (`WindowsElementStore`). Reads foreground UI elements with bounding boxes so Gemini can click `#N` directly instead of guessing pixels. Capped at `_WIN_MAX_ELEMENTS = 90` (actionable controls prioritized first) to reduce input tokens and latency.
- `src/freefall/audio/tts_win.py` — Zero-cost offline Windows SAPI (`SAPI.SpVoice`) spoken short replies (`--speak`). Strips internal debug strings like `step_done` and `(p=0.82)` so TTS never reads probabilities aloud.
- `src/freefall/audio/ptt_win.py` — Global Push-to-Talk (`Ctrl+Space`, `--ptt`, no wake-word/VAD wait).
- `src/freefall/live/win_live.py` — Full-duplex Gemini Live Voice (`gemini-live-duplex-1`, `--live-voice`).

### Modified Core Files
- `src/freefall/audio/vad.py` — Added `is_human_speech(pcm, rate=16000)` (<2 ms numpy FFT spectral filter checking 300–3400 Hz vocal band, >3600 Hz clank rejection, ZCR, and >=200 ms sustained frames). Rejects kitchen utensils, fan hum, knocks, and silence so `00:00` phantom triggers are eliminated.
- `src/freefall/audio/voice.py` — Skips redundant `partial()` calls in `finals_raw` mode; runs `is_human_speech()` before STT when `speech_filter=True`.
- `src/freefall/act/executor.py` — Executes `el_press`, `el_focus`, `el_type` (handles `cmd.args["element"]` dict directly) and populates `ExecResult.screen_xy` for exact cursor sync.
- `src/freefall/commands.py` — Strips leading `#` in `task done #N` / `task activate #N`.
- `src/freefall/providers/_http.py` — Lowered remote `DEFAULT_TIMEOUT` read timeout to `15.0s` (from `60.0s`) so Gemini `HTTP 503` / hangs retry quickly. `LOCAL_TIMEOUT` stays `300.0s`.
- `src/freefall/safety/killswitch.py` — Added `KillSwitch.reset()` so a single denied command stops only that task instead of shutting down continuous voice mode.
- `src/freefall/brain/loop.py` —
  - Emits live `pointer` events with exact `(x, y)` on every action for lockstep cursor sync.
  - Normalized `#N` `_same_batch_streak` repeat guard (stops duplicate tab loops).
  - Resets per-task state (`confirmed`, `feedback`, `said`, `extra_images`, `_changing_areas`, repeat counters) at the start of `Brain._run()` so new commands never inherit older tasks.
  - Raised `replan_min_area` (`0.02` -> `0.08`), raised `needs_replan` abort threshold (`0.6` -> `0.85`), skips replan before `self._turn_commands == 0`, and throttles `_replan_watch` to once every `3.0s` (stops playing videos from aborting healthy turns).
- `src/freefall/brain/prompt.py` — Added rules for:
  - No unrequested Enter when user says `"type X"`.
  - Continue from the next incomplete step in multi-step tasks (never repeat done steps).
  - Confirm before sending WhatsApp/email/chat messages.
  - Never re-click already-active toggles (`"(active)"`, `"click to remove"`).
  - Use YouTube keyboard shortcuts (`k`, `m`, `f`, `shift+.`, `shift+,`, `up`/`down`) instead of chasing auto-hiding Settings menus.
  - Never press `alt+f4` more than once per task.
  - Never call `inspect` on the full screen (`0 0 1000 1000`); stop repeating after two no-change clicks.
- `src/freefall/cli.py` —
  - `--wake-word auto` smart conversation filter + `_is_obvious_command()` fast path.
  - `_POLITE_LEAD` (strips `can you`, `could you`, `when you`, `will you`, `would you`, etc.) + `_POLITE_TRAIL` (strips `also`, `too`, `now`, `please`, `as well`) + stutter fix (`close minimize` -> `minimize`).
  - `_resolve_windows_app()` direct exe launcher (never runs `*Setup*` / `*Installer*`). Includes `browser` (`msedge.exe`), `antigravity` (`Antigravity.exe`), `opencode` (`opencode-desktop.exe`), Brave, Chrome, Edge, Telegram, VS Code, Explorer, etc.
  - 0 ms instant actions in `_try_instant_windows_action()`:
    - Instant stop/cancel (`_STOP_ONLY_RE`, catches `"Stop, stop, stop, stop."`).
    - Instant YouTube `k`/`m` for `pause`/`play`/`resume`/`mute`/`unmute`.
    - Instant tabs (`ctrl+t`, `ctrl+w`, `ctrl+tab`, `ctrl+r`, `alt+left`).
    - Targeted Win32 `ShowWindow` minimize/maximize and `PostMessageW(..., WM_CLOSE, 0, 0)` (File Explorer matches strictly by `CabinetWClass`; returns `"File Explorer is already closed."` if none open).
  - `_is_protected_hwnd()` protects Tk overlays, desktop (`Progman`/`WorkerW`), taskbar (`Shell_TrayWnd`), and Freefall consoles.
  - `_smart_confirm()` keeps real destructive/send/WhatsApp/high-risk Y/N prompts, auto-allows low-risk (`< 0.25`) already-active UI toggles on non-sensitive pages, denies `alt+f4` on protected windows, and denies a second `alt+f4` in the same task.
  - Continuous mode only exits on `"Esc pressed twice"` or `"Ctrl+C"`; per-task denials call `killswitch.reset()` and return to `LISTENING`.
  - Auto-clears stale unfinished tasks in `tasks.sqlite` at voice session start; TTS speaks `"Done."` instead of raw `step_done (p=...)` summaries.
- `tools/freefall-companion.py` —
  - Canopy Orange Drop cursor + ripples + comet trail + Glass Pill HUD + Drop tray icon.
  - Uses `root_hwnd(win)` (`GetAncestor(h, GA_ROOT)`) so `WS_EX_TOPMOST` applies to the real top-level frame.
  - Live `pointer` + `screen_xy` + `GetCursorPos` tracking at 40 Hz (`25 ms`) while animating (`step = 0.65`).
  - `protocol("WM_DELETE_WINDOW", lambda: None)` on both `canvas_win` and `banner` so `Alt+F4` can never close the overlay.
  - Tracks `self._user_hidden` and periodically checks `winfo_viewable()` + `user32.IsIconic(hwnd)` every `1.0s` (with `sys.platform == "win32"`, replacing the old undefined `IS_WIN` bug) to auto-restore and re-assert topmost.
  - Paints cursor immediately on startup.
  - Clears `self.task`, `self.heard`, `self.feed`, and `self.flash` on every return to `LISTENING`, and syncs `self.task` from `Task: ...` on every `turn` event so old speech never re-appears while thinking.
  - Tray menu launchers for Voice, Push-to-Talk, and Full-Duplex Live Voice.
- `.gitignore` — Added `tools/smoke/*.wav`.

---

## 5. Known Issues & Limitations
- **Google API `HTTP 503` / `ReadTimeout` spikes:** `gemini-3.1-flash-lite` intermittently throws `503` ("high demand") or read timeouts. Now fails fast at `15.0s` and retries once, but cloud latency spikes still happen during Google load events.
- **DRM & protected players (Prime Video, Netflix, etc.):** Screen capture or synthetic clicks may yield no visible change (e.g. Prime Video `"play season 2 episode 8"` clicked 3 times with zero visual delta).
- **Turn-based VLM speed limits:** At ~2–4s per turn (max 10 turns), the agent cannot play real-time arcade games continuously (e.g. 2048 for 60s) or draw complex art cleanly in MS Paint / Blender.
- **Apps with `elements=0` (e.g. WhatsApp Desktop / some Electron or UWP apps):** Falls back to pixel coordinates, which are slower and less accurate than UIA `#N` clicks.
- **STT mishearings in noisy rooms:** Even with `_POLITE_LEAD` expansions and the spectral filter, Gemini STT can occasionally transcribe words slightly off (e.g. `"Can you"` -> `"When you"` or clipped phrases).
- **Upstream `README.md` still shows Freefall branding:** `origin` (`OpenDive`) still displays Freefall's original README/logo and 57 upstream commits; update `README.md` if you want OpenDive-specific docs on GitHub (keep the MIT `LICENSE`).
- **Companion top-panel bugs when editing:** Always check for silent `NameError` inside `try/except` blocks using the `symtable` audit below.

---

## 6. Verification Checklist (Run After Every Edit)
```powershell
$env:GEMINI_API_KEY = (Get-ItemProperty 'HKCU:\Environment' -Name GEMINI_API_KEY -ErrorAction SilentlyContinue).GEMINI_API_KEY

# 1. Core unit tests
.venv\Scripts\python.exe -m pytest tests/test_elements.py tests/test_commands.py -q

# 2. All 4 smoke tests
.venv\Scripts\python.exe tools/smoke/smoke_wake.py
.venv\Scripts\python.exe tools/smoke/smoke_confirm.py
.venv\Scripts\python.exe tools/smoke/smoke_tray_launch.py
.venv\Scripts\python.exe tools/smoke/smoke_companion.py
```

### Static Undefined-Global Audit (Catches Silent `NameError` in `try/except`)
```powershell
@'
import builtins, pathlib, symtable
BUILTINS = set(dir(builtins)) | {"__file__", "__name__", "__doc__", "__package__", "__spec__", "__annotations__"}
for path in [
    "tools/freefall-companion.py",
    "src/freefall/cli.py",
    "src/freefall/brain/loop.py",
    "src/freefall/audio/tts_win.py",
    "src/freefall/act/uia_win.py",
    "src/freefall/safety/killswitch.py",
    "src/freefall/providers/_http.py",
    "src/freefall/brain/prompt.py",
]:
    src = pathlib.Path(path).read_text(encoding="utf-8")
    st = symtable.symtable(src, path, "exec")
    mod = {s.get_name() for s in st.get_symbols() if s.is_assigned() or s.is_imported() or s.is_namespace()}
    bad = []
    def walk(t):
        for s in t.get_symbols():
            if s.is_global() and not s.is_assigned() and not s.is_imported():
                n = s.get_name()
                if n not in mod and n not in BUILTINS:
                    bad.append((t.get_name(), n))
        for ch in t.get_children():
            walk(ch)
    walk(st)
    print(("FAIL " + path + " " + str(bad)) if bad else ("OK " + path))
'@ | .venv\Scripts\python.exe -
```
