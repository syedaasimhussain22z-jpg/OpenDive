@echo off
rem OpenDive/Freefall PUSH-TO-TALK mode (hold Ctrl+Space to speak, release to run immediately).
rem Zero VAD silence wait, zero background chatter triggers, spoken short replies enabled.
rem Esc x2 stops everything.
cd /d "%~dp0.."
.venv\Scripts\python.exe tools\freefall-companion.py --cwd . --run run --voice --live --yes-live --continuous --ptt --speak --max-turns 10
