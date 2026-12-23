@echo off
rem Freefall companion v2 — tray icon + click-through overlay + mic meter.
rem Double-click = watch mode: tails runs\ in this repo (overlay + tray).
rem Any arguments pass through, e.g.:
rem   freefall-companion.cmd --selftest
rem   freefall-companion.cmd --run -- run --voice --live
cd /d "%~dp0.."
.venv\Scripts\python.exe tools\freefall-companion.py %*
