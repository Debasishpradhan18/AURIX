# AURIX Milestone M8 — Wake Word & Futuristic Desktop Interface Progress Report

## Implemented Features (M8.1 – M8.7)

1. **M8.1 — Desktop Foundation & Non-Blocking Backend Bridge (`aurix/ui/events.py`, `aurix/ui/backend_bridge.py`, `aurix/ui/app.py`, `main.py`)**
   - `AurixBackendHost` runs the entire M0–M7 `asyncio` runtime (`LiveSessionManager`, `TaskController`, `OrchestrationEngine`, `MemoryManager`, `WorkflowObservationEngine`, `WorkflowExecutionEngine`, `AudioIO`) on a dedicated daemon thread so the Qt GUI event loop never blocks.
   - `UiEventBus` + `derive_core_state()` map real backend states strictly to all 11 Central AI Core states (`OFFLINE`, `STANDBY`, `LISTENING`, `THINKING`, `SPEAKING`, `EXECUTING`, `LEARNING`, `WAITING_FOR_APPROVAL`, `INTERRUPTED`, `MUTED`, `ERROR`).
   - Added `--gui` and `--minimized` launch flags in `main.py`.

2. **M8.2 — Futuristic Dark Theme & Animated Central AI Core (`aurix/ui/theme.py`, `aurix/ui/core_widget.py`, `aurix/ui/qml/AiCoreStatus.qml`, `aurix/ui/pages/dashboard_page.py`)**
   - Obsidian-midnight (`#05070D`) + electric cyan (`#00F0FF`) & violet (`#8B5CF6`) theme (plus configurable `midnight_violet` theme variant), responsive high-DPI scaling, glassmorphic cards, and `reduced_motion` / minimize animation throttling.
   - `AiCoreOrbWidget` (`QPainter`) reacts smoothly to real mic/speaker RMS amplitude from `aurix/audio.py` and `aurix/live.py`; `QmlCoreStatusPill` renders `AiCoreStatus.qml` via Qt Quick (`QQuickWidget`) with automatic graceful fallback if a system lacks an active RHI backend.
   - `DashboardPage` shows live connection status, microphone state, registered tool count (`39`), memory & workflow counts, live `psutil` CPU/RAM gauges, AURIX RSS MB, active plan, completed tasks, and failed/attention tasks.

3. **M8.3 — Conversation & Task Management Pages (`aurix/ui/pages/conversation_page.py`, `aurix/ui/pages/tasks_page.py`)**
   - Unified Conversation stream supporting text & Gemini Live voice transcripts, per-item/full clipboard copy, mic mute/unmute, speaker output toggle, push-to-talk activate, stop generation, new conversation, and clear.
   - `TasksPage` inspects active `ExecutionPlan` steps, tool names, attempts, verification output, elapsed duration, and controls (`Pause`, `Resume`, `Retry Safely`, `Cancel Task`, `Inspect Details`).

4. **M8.4 — Local Wake Word Standby, System Tray & Global Shortcuts (`aurix/wake_word.py`, `aurix/ui/tray.py`, `aurix/ui/shortcuts.py`, `aurix/live.py`)**
   - `WakeWordEngine` monitors 16 kHz PCM frames locally using WebRTC VAD + energy threshold + 2-syllable onset cadence + `2.5s` cooldown + configurable sensitivity and synthesized local 24 kHz activation chime, with instant Push-To-Talk / `Ctrl+Alt+A` fallback and configurable inactivity auto-standby (`35.0s`).
   - `LiveSessionManager._audio_sender_loop()` enforces **zero cloud audio streaming while in STANDBY**.
   - `AurixTrayController` (`QSystemTrayIcon`) provides minimize-to-tray, restore, toggle mic, start conversation, emergency stop, toggle floating mini assistant, live status tooltip, and clean exit.
   - `Win32GlobalHotkeyBridge` (`RegisterHotKey` + Qt `QAbstractNativeEventFilter`) + `QShortcut` fallbacks register `Ctrl+Alt+A`, `Ctrl+Alt+M`, `Ctrl+Alt+S` with duplicate/syntax conflict detection.

5. **M8.5 — Memory & Workflow Management UI (`aurix/ui/pages/memory_workflow_page.py`)**
   - Full search, list, edit, delete, preferences viewer, rolling conversation summary inspector, retention selector, persistent memory toggle, and private session toggle for M6.
   - Visible red/cyan `WORKFLOW OBSERVATION ACTIVE` banner, consent-gated start/stop observation, workflow execution with editable JSON parameters, version history + restore/rollback, run history, and deletion for M7.

6. **M8.6 — Permission Center & Settings (`aurix/ui/pages/permissions_page.py`, `aurix/ui/pages/settings_page.py`, `aurix/ui/settings_store.py`)**
   - Permission Center displays requested action, resource, reason, risk level, expected consequences, and task context with explicit `Approve`, `Reject`, and `Cancel Task` actions wired to `OrchestrationEngine.approve_pending()` (never bypassing backend policy).
   - Settings page persists preferences to `workspace/aurix_ui_settings.json` (never writing or displaying full `GEMINI_API_KEY`; shows masked status via `mask_secret`), supports explicit opt-in Windows Startup (`HKCU\Software\Microsoft\Windows\CurrentVersion\Run`), theme, reduced motion, wake sensitivity, audio devices, and shortcut validation.

7. **M8.7 — Floating Mini Assistant (`aurix/ui/mini_assistant.py`)**
   - Frameless draggable compact widget with live mini AI core orb, standby/task status, latest reply preview, `Talk`, `Mute`, `Stop`, `Expand`, `Hide`, toggleable Always-on-Top, and persisted `(x, y)` coordinates.

---

## Screenshots of the Rendered Application

Captured directly from `AurixMainWindow` and `MiniAssistantWindow` on Windows (`PySide6==6.12.1`):
- [Dashboard & AI Core](file:///C:/Users/Debasish%20Pradhan/.gemini/antigravity/brain/0204b59c-96f8-4a6a-a65d-870140460a40/m8_screenshots/01_dashboard.png)
- [Memory & Workflows View](file:///C:/Users/Debasish%20Pradhan/.gemini/antigravity/brain/0204b59c-96f8-4a6a-a65d-870140460a40/m8_screenshots/03_memory_workflows.png)
- [Settings & Privacy Controls](file:///C:/Users/Debasish%20Pradhan/.gemini/antigravity/brain/0204b59c-96f8-4a6a-a65d-870140460a40/m8_screenshots/04_settings.png)
- [Floating Mini Assistant](file:///C:/Users/Debasish%20Pradhan/.gemini/antigravity/brain/0204b59c-96f8-4a6a-a65d-870140460a40/m8_screenshots/05_mini_assistant.png)

---

## Dependencies Added

- Installed `PySide6==6.12.1` (`PySide6>=6.8.0` added to `requirements.txt`, compatible with Windows 11 Python `3.14.3` via `cp310-abi3`).

## Wake Word Implementation Details & Limitations

- Verified offline `.venv` packages: no custom pre-trained offline openWakeWord/Porcupine `"Hey Aurix"` `.onnx`/`.ppn` neural wake-word model is bundled or trained for `"Hey Aurix"`.
- Therefore M8 implements a local low-CPU `WakeWordEngine` (`webrtcvad` + RMS energy + multi-syllable onset cadence window + `2.5s` anti-false-trigger cooldown + synthesized local activation chime) paired with instant Push-To-Talk and global `Ctrl+Alt+A` hotkey fallback, preserving zero cloud streaming during standby. Because this acoustic detector does not perform full phonetic keyword spotting without a dedicated trained `"Hey Aurix"` model, other 2-syllable voiced speech nearby can also wake at high sensitivity unless lowered or paired with Push-To-Talk.

---

## Measured Performance (Windows `PySide6`, native render)

- **Desktop Window Startup Time:** `1525.1 ms` (cold backend + SQLite + PySide6 window initialization; offscreen `234.8 ms`).
- **UI Snapshot & Telemetry Refresh Latency (`win.refresh_all()`):** `2.60 ms` (`1.94 ms` initial native pass; well under 16 ms budget).
- **Process Memory (`psutil` RSS):** `348.2 MB` native (`205.7 MB` offscreen).
- **Idle CPU Usage (`proc_cpu`, 0.2s window):** `0.0%`; Central AI Core orbital timer automatically stops when minimized to tray or `OFFLINE`.

---

## Security & Privacy Safeguards

- Persistent top indicator bar displays live `MIC`, `SCREEN`, `WORKFLOW OBS`, and `Approvals` states at all times.
- Zero cloud microphone transmission while in `STANDBY` (`_standby=True` enforced in `LiveSessionManager._audio_sender_loop`).
- Local Emergency Stop (`Ctrl+Alt+S` / tray / button) halts playback, pauses/cancels tasks, and stops workflow observation without cloud connectivity.
- `mask_secret()` hides API keys; `save_ui_settings()` strips any secret keys; Windows startup registry (`set_windows_startup`) defaults OFF and changes only on explicit user opt-in.

---

## Verification & Actual Test Results

- **M8 Suite (`.\.venv\Scripts\python.exe -m unittest tests.test_m8_desktop_ui_and_wake_word -v`):**
  - `3` test methods (covering Tests 1–15, wake word cadence/cooldown, zero standby cloud transmission, shortcut conflicts, tray/mini persistence, offline errors, and clean shutdown) ran in `1.049s` — **OK** (`0` failures, `0` errors).
- **Full Repository Suite (`.\.venv\Scripts\python.exe -m unittest discover -s tests -v`):**
  - `77` tests ran in `31.001s` — **OK** (`0` failures, `0` errors, `0` skipped).
- **Configuration Check (`.\.venv\Scripts\python.exe main.py --check`):**
  - `Configuration looks valid.` (`39` registered tools).
- **Modified / Added Files:**
  - `requirements.txt`, `README.md`, `M8_PROGRESS.md`, `main.py`, `aurix/approvals.py`, `aurix/audio.py`, `aurix/live.py`, `aurix/wake_word.py`
  - `aurix/ui/__init__.py`, `aurix/ui/events.py`, `aurix/ui/settings_store.py`, `aurix/ui/shortcuts.py`, `aurix/ui/theme.py`, `aurix/ui/qml/AiCoreStatus.qml`, `aurix/ui/core_widget.py`, `aurix/ui/mini_assistant.py`, `aurix/ui/tray.py`, `aurix/ui/backend_bridge.py`, `aurix/ui/main_window.py`, `aurix/ui/app.py`, `aurix/ui/pages/*.py`
  - `tests/test_m8_desktop_ui_and_wake_word.py`
- **Not Run:** Live voice interaction with physical microphone/speakers against the cloud Gemini Live API from inside the desktop GUI.

---

## Manual Testing Instructions

```powershell
.\.venv\Scripts\python.exe main.py --gui
```

1. Confirm AURIX opens in **STANDBY** with `MIC: LOCAL STANDBY (NOT STREAMING)` and `0` cloud audio transmitted until activated.
2. Speak `"Hey Aurix"` (or press `Ctrl+Alt+A` / `Activate`) and test real-time conversation + AI Core voice amplitude pulsing.
3. Ask AURIX to open YouTube or create a report, watch `Tasks & Plans` step statuses and `Permission Center` approval prompts.
4. Test `Ctrl+Alt+S` emergency stop, `Floating Mini Assistant`, minimize-to-tray + tray restore, toggling theme/reduced motion in `Settings`, restarting, and `Exit AURIX` via tray.
