@echo off
rem OpenDive/Freefall daily VOICE driver: companion (tray + overlay) + continuous voice session.
rem After it starts, wait for the banner to say LISTENING. Smart auto mode filters casual
rem conversation and runs clear desktop commands directly. Esc x2 stops everything.
rem Confirm prompts (sensitive apps/actions) appear as a dark window: answer with Y or N
rem on the KEYBOARD — moving the mouse cancels the pending action.
rem No answer within 60 s = refused (safe default).
rem Tray menu: "Stop session" ends the voice session, "Quit" closes everything.
cd /d "%~dp0.."
.venv\Scripts\python.exe tools\freefall-companion.py --cwd . --run run --voice --live --yes-live --continuous --wake-word auto --speak --max-turns 10
