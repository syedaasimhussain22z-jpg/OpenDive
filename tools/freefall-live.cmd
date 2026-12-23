@echo off
rem OpenDive/Freefall FULL-DUPLEX LIVE VOICE (gemini-live-duplex-1):
rem Continuous 2-way voice + 1 fps screen + instant barge-in + UIA element control.
rem Speak naturally; talk over it anytime to interrupt. Esc x2 stops everything.
cd /d "%~dp0.."
.venv\Scripts\python.exe tools\freefall-companion.py --cwd . --run run --live --yes-live --live-voice
