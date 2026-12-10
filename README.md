# AURIX — Windows Desktop Voice Agent (M9 Self-Correction & Error Recovery)

**AURIX** (*Advanced Unified Reasoning & Intelligent eXecution*) is a voice-first Windows desktop agent powered by the Gemini Live API (`google-genai`), Gemini multimodal vision (`gemini-2.5-flash`), Windows UI Automation (`uiautomation`), `mss`, `sounddevice`, real-time audio DSP (`numpy`, `webrtcvad-wheels`), local wake-word standby, a PySide6 + Qt Quick/QML futuristic desktop interface (`PySide6`), Playwright browser automation, document/spreadsheet/presentation tooling, an autonomous M5 planning/verification/replanning engine, M6 persistent SQLite + FTS5 memory, an M7 self-learning versioned workflow engine, and M9 self-correction (failure detection, root-cause analysis, bounded retry & recovery memory, checkpoints, and system health monitoring).

---

## Project Structure

```text
AURIX/
  AGENTS.md                         # Workspace engineering rules
  AURIX_PROJECT_REPORT.md           # Project requirements & technical specification
  main.py                           # CLI entry point (voice + text fallback + device/duplex flags)
  requirements.txt                  # Runtime dependencies
  .env.example                      # Local environment placeholder template
  .gitignore                        # Excludes .venv, .env, workspace/, __pycache__
  aurix/
    __init__.py
    config.py                       # Environment configuration & safe validation
    security.py                     # Allowlists, path canonicalization, URL/folder/shell guardrails
    approvals.py                    # M5 risk-based human approval classification
    actions.py                      # Core ActionResult contract and legacy note/time handlers
    controller.py                   # Task lifecycle state, timeouts, idempotency, local cancellation
    dsp.py                          # 24->16 kHz speaker reference, NLMS AEC, noise suppression, WebRTC VAD
    audio.py                        # 16 kHz/24 kHz PCM I/O, device selection, AudioState, duplex gating
    wake_word.py                    # M8 local 'Hey Aurix' wake-word cadence detector, chime & PTT fallback
    live.py                         # Gemini Live adapter, echo-safe streaming, standby gating, tool dispatch
    ui/
      __init__.py
      events.py                     # M8 thread-safe backend->GUI event bus & 11-state AI Core mapping
      settings_store.py             # M8 secret-safe UI settings JSON + explicit opt-in Windows startup
      shortcuts.py                  # M8 Win32 global hotkeys (Ctrl+Alt+A/M/S) & conflict validation
      theme.py                      # M8 obsidian-midnight & violet QSS themes
      qml/AiCoreStatus.qml          # M8 Qt Quick/QML AI Core status component
      core_widget.py                # M8 animated Central AI Core orb + QML pill wrapper
      mini_assistant.py             # M8 draggable floating mini assistant window
      tray.py                       # M8 Windows system tray menu & controls
      backend_bridge.py             # M8 non-blocking asyncio worker bridging GUI & M0-M7 runtime
      main_window.py                # M8 6-workspace PySide6 desktop application
      app.py                        # M8 desktop application launcher
      pages/                        # Dashboard, Conversation, Tasks, Memory/Workflows, Permissions, Settings
    memory/
      __init__.py
      models.py                     # M6 MemoryRecord, EpisodicRecord, ProceduralRecord schemas
      store.py                      # M6 SQLite WAL + FTS5 persistence & retention storage
      semantic.py                   # M6 FTS5 + vector cosine + recency/confidence retrieval
      extractor.py                  # M6 privacy-aware preference/sensitivity classification
      manager.py                    # M6 centralized MemoryManager & planner context builder
      task_context.py               # M5/M6 in-session state, rolling summary & object refs
    planner/
      __init__.py
      task_models.py                # M5 ExecutionPlan, PlanStep, RetryPolicy data models
      intent.py                     # M5 natural intent & control directive analyzer
      planner.py                    # M5 dynamic multi-step task decomposition
      validator.py                  # M5 DAG & policy plan validator
      replanner.py                  # M5 safe failure recovery & alternative planning
    orchestrator/
      __init__.py
      state.py                      # M5 OrchestratorState & spoken ProgressUpdate payloads
      verifier.py                   # M5 post-step outcome verification
      executor.py                   # M5 dependency template resolution & bounded retries
      engine.py                     # M5 Observe-Plan-Validate-Act-Verify-Replan loop
    vision/
      __init__.py
      screen_capture.py             # M4.1 DPI-aware multi-monitor in-memory screen capture
      analyzer.py                   # M4.2 Multimodal Gemini screen analysis + secret scrubbing
      ui_recognition.py             # M4.3 Windows UI Automation + visual fallback recognition
    workflows/
      __init__.py
      models.py                     # M7 ObservationSession, RecognizedAction & WorkflowVersionRecord
      observer.py                   # M7.1/M7.2 Consented observation & structured action recognition
      extractor.py                  # M7.3/M7.9 Workflow extraction, diffing & controlled optimization
      store.py                      # M7.4 Versioned SQLite workflow repository & audit logs
      learner.py                    # M7.5/M7.6 Repetition detection & approval-gated improvements
      executor.py                   # M7.5 Parameterized workflow execution via M5 validator/orchestrator
    recovery/
      __init__.py
      models.py                     # M9 FailureSignal, RootCauseReport, RecoveryPlan & HealthSnapshot
      detector.py                   # M9.1 Failure detection & policy-violation separation
      rca.py                        # M9.2 Root cause analysis & resource correlation
      planner.py                    # M9.3/M9.4 Bounded retry & alternative tool selection
      checkpoints.py                # M9.5 Task checkpoints & authorized file rollback
      health.py                     # M9.6 CPU, RAM, disk, audio, DB & live health monitor
      memory.py                     # M9.7 Secret-scrubbed SQLite recovery memory store
    tools/
      __init__.py
      registry.py                   # Modular schema-driven ToolRegistry for Gemini Live
      windows_apps.py               # Windows app discovery, verified launch, Win32 window control
      system_tools.py               # Master volume, folders, file search/organization, screenshots, sysinfo
      browser_tools.py              # Playwright Chrome/Edge/Brave tabs, Google search, visible UI interaction
      youtube_tools.py              # YouTube search, autoplay handling, verified media playback control
      desktop_interaction.py        # M4.4/M4.5 Observe-Act-Verify Win32 SendInput + UIA interaction
      document_tools.py             # M5/M7 document reading/creation, PPTX decks & CSV/XLSX analysis + charts
      memory_tools.py               # M6 async voice tools for memory recall, storage & history
      workflow_tools.py             # M7 async voice tools for workflow observation, running & versioning
      recovery_tools.py             # M9 async voice tools for health checks, recovery log & rollback
      builtin.py                    # Default M9 tool registration factory (42 tools total)
  tests/
    test_actions.py                 # Core local action & boundary checks
    test_controller.py              # Policy, idempotency, timeouts, cancellation tests
    test_live_and_audio.py          # Audio buffer bounds, mute privacy, Live dispatch tests
    test_audio_echo_and_vad.py      # AEC, double-talk, VAD, noise suppression, duplex tests
    test_m3_execution_engine.py     # M3 app, browser, YouTube, system, and security tests
    test_app_discovery_and_launch.py # Store AppIDs, StartApps, Start Menu, Registry, fuzzy match tests
    test_m4_1_screen_capture.py     # M4.1 screen capture tests
    test_m4_2_vision_analyzer.py    # M4.2 multimodal vision tests
    test_m4_3_ui_recognition.py     # M4.3 UIA & visual fallback tests
    test_m4_4_and_m4_5_interaction.py # M4.4/M4.5 desktop interaction & Observe-Act-Verify tests
    test_m4_6_acceptance_and_voice.py # M4.6 end-to-end mocked voice & 10 acceptance scenarios
    test_m5_planner_and_orchestrator.py # M5 planner, validator, replanner & 10 workflows
    test_m6_memory_and_personalization.py # M6 SQLite persistence, FTS5, privacy, planner & 8 tools
    test_m7_self_learning_workflows.py # M7 observation, extraction, versioning, optimization & 12 tests
    test_m8_desktop_ui_and_wake_word.py # M8 wake-word standby, UI pages, shortcuts, tray, mini & lifecycle
    test_m9_self_correction_and_recovery.py # M9 RCA, bounded retry, checkpoints, health & recovery memory
```

---

## Setup (Windows PowerShell)

1. Create a virtual environment and install dependencies (tested on Python 3.14.3; target specification is Python 3.11/3.12):

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

2. Optional: if neither Google Chrome, Microsoft Edge, nor Brave is installed and you want Playwright's bundled Chromium fallback:

```powershell
.\.venv\Scripts\python.exe -m playwright install chromium
```

3. Create your local `.env` from `.env.example` (never commit `.env` or share keys):

```powershell
Copy-Item .env.example .env
# Edit .env locally to set GEMINI_API_KEY and optional audio/browser settings
```

4. Check audio devices and configuration without connecting to the cloud:

```powershell
.\.venv\Scripts\python.exe main.py --list-devices
.\.venv\Scripts\python.exe main.py --check
```

---

## Capabilities (42 Registered Tools)

Gemini selects tools dynamically from `ToolRegistry` (`aurix/tools/builtin.py`) with schema and policy validation:

* **Application & Window Control ([aurix/tools/windows_apps.py](file:///d:/AURIX/aurix/tools/windows_apps.py)):**
  * `list_installed_apps` — Discover installed Windows apps across Microsoft Store (`Get-StartApps` AppUserModelIDs), Start Menu `.lnk` shortcuts, Windows Registry (`App Paths` and `Uninstall`), and custom directories (`AURIX_APP_DIRS`), with automatic TTL/miss cache refresh and dangerous shell/admin binaries blocked.
  * `open_app` — Case-insensitive and fuzzy app matching, safe launching (including `explorer.exe shell:AppsFolder\<AppID>` for Store apps), visible-window launch verification, clear `APP_NOT_INSTALLED` vs `APP_NOT_DISCOVERED` vs `LAUNCH_FAILED` reporting, and official web version offers (`official_web_url`) when desktop apps are unavailable.
  * `manage_window` — `list`, `focus`, `minimize`, `maximize`, `restore`, or `close` (closing requires explicit confirmation).
* **Browser Control (`aurix/tools/browser_tools.py`):**
  * `browser_open_url` — Open validated `http://`/`https://` URLs in Chrome, Edge, or Brave via Playwright.
  * `browser_search_google` — Search Google and extract top visible titles/URLs (marked as `[UNTRUSTED_DATA]`).
  * `browser_manage_tabs` — `list`, `new`, `switch`, `close` tabs.
  * `browser_interact` — `click`, `type`, `press_key`, `scroll`, `read_text` on visible elements (sensitive actions require confirmation).
* **YouTube & Media Control (`aurix/tools/youtube_tools.py`):**
  * `youtube_play` — Search YouTube, select best result, handle autoplay restrictions, and verify `<video>` time progression.
  * `youtube_control` — `pause`, `resume`, `mute`, `unmute`, `volume`, `next`, `status` with post-action `<video>` verification.
* **Autonomous Task Planning & Document Execution (`aurix/planner/*`, `aurix/orchestrator/*`, `aurix/tools/document_tools.py`):**
  * `run_autonomous_task` — Decompose complex goals into dependency-ordered plans, validate DAG/security rules, execute with progress updates, verify postconditions, and dynamically replan on failures.
  * `manage_task_execution` — Control active multi-step tasks (`continue`, `stop`, `cancel`, `skip`, `try_another_way`, `approve`, `deny`, `explain`).
  * `read_document`, `create_document`, `create_presentation`, `analyze_spreadsheet` — Read `.txt`/`.md`/`.csv`/`.json`/`.docx`/`.pdf` files safely, create verified `.txt`/`.md`/`.docx` outputs, build/verify/open `.pptx` presentations, and analyze `.csv`/`.xlsx` spreadsheets with optional verified bar/line/pie chart PNGs.
* **Screen Vision & Desktop UI Interaction (`aurix/vision/*`, `aurix/tools/desktop_interaction.py`):**
  * `inspect_screen` — Permission-gated, in-memory screen capture (`active_window`, `monitor`, `region`, `full_virtual`) with DPI scaling and Gemini multimodal analysis (`GEMINI_VISION_MODEL=gemini-2.5-flash`), secret/password redaction, and uncertainty reporting.
  * `inspect_ui_elements` — Inspect accessible UIA controls (buttons, inputs, checkboxes, menus, lists) in the active window without sending screenshots to the cloud (password fields redacted).
  * `interact_ui` — Observe-Act-Verify desktop interaction (`click`, `double_click`, `right_click`, `type`, `shortcut`, `scroll`, `move`, `select`), preferring Windows UI Automation semantic patterns first and falling back to DPI-aware Win32 `SendInput` coordinates only when needed. Sensitive targets (`send`, `submit`, `pay`, `delete`, `alt+f4`) require explicit confirmation (`confirmed=true`).
* **Long-Term Memory & Personalization (`aurix/memory/*`, `aurix/tools/memory_tools.py`):**
  * `remember_information`, `recall_information`, `update_memory`, `forget_information`, `search_memory`, `list_memories`, `get_task_history`, `retrieve_user_preferences` — Persistent local SQLite + FTS5 memory across restarts (`workspace/aurix_memory.db` by default), conflict/duplicate resolution, episodic timeframe queries (`today`, `yesterday`, `last_week`), preference-informed planning, procedural step revalidation, secret blocking, and explicit confirmation gates for sensitive info or bulk wipe.
* **Self-Learning Workflow Engine (`aurix/workflows/*`, `aurix/tools/workflow_tools.py`):**
  * `start_workflow_observation`, `control_workflow_observation` — Consent-gated workflow observation with visible active indicator, pause/resume/stop controls (no audio/video recording, passwords/OTPs excluded), and validated step extraction.
  * `manage_workflows`, `run_workflow`, `improve_workflow` — Persist versioned workflows in local SQLite, suggest automation when tasks repeat (approval required), run workflows with new reusable input parameters after precondition verification, propose feedback/optimization diffs, approve updates, roll back versions, explain failures, and delete workflows.
* **Desktop Interface, Local Wake Word & Tray (`aurix/wake_word.py`, `aurix/ui/*`):**
  * **Desktop UI (`--gui`, `--minimized`):** PySide6 + Qt Quick/QML dark interface with animated 11-state audio-reactive AI Core orb, Dashboard, Conversation stream, Tasks monitor, Memory & Workflow managers, Permission Center, Settings page, floating mini assistant, Windows system tray, and configurable Win32 global shortcuts (`Ctrl+Alt+A`, `Ctrl+Alt+M`, `Ctrl+Alt+S`).
  * **Local Wake Word Standby:** Local `"Hey Aurix"` WebRTC VAD multi-syllable onset cadence + cooldown + push-to-talk fallback (`Ctrl+Alt+A`) keeps cloud microphone audio completely stopped while in standby.
* **Self-Correction, Health & Recovery (`aurix/recovery/*`, `aurix/tools/recovery_tools.py`):**
  * `get_system_health`, `inspect_recovery_history`, `rollback_task_checkpoint` — Failure detection (`FailureDetector`), root-cause analysis (`RootCauseAnalyzer`), bounded backoff retry & alternative validated tool selection (`RecoveryPlanner`), authorized file checkpoints & verified rollback (`CheckpointManager`), CPU/RAM/disk/DB/audio/live health checks (`SystemHealthMonitor`), and SQLite recovery memory (`RecoveryMemoryStore`).
* **System & Workspace Control (`aurix/tools/system_tools.py`, `aurix/actions.py`):**
  * `control_volume` — Verified Windows master volume (`get`, `set`, `up`, `down`, `mute`, `unmute`) via `pycaw`.
  * `open_folder` — Open authorized folders (`workspace`, `desktop`, `documents`, `downloads`, `pictures`, `music`, `videos`).
  * `search_files`, `organize_folder` — Bounded file search and non-overwriting folder organization (`by_type` / `by_date`) inside authorized directories with preview & confirmation gates.
  * `capture_screenshot` — Save PNG into `workspace/screenshots/` only after explicit user permission (`confirmed=true`).
  * `get_system_info` — CPU, RAM, disk, and battery metrics via `psutil`.
  * `get_local_time`, `create_note` — Verified local time and UTF-8 workspace notes without overwriting.

---

## Audio Modes & Interruption Behavior

* **`half_duplex` (default):** Pauses microphone streaming while AURIX's speaker playback + `AURIX_SPEECH_HOLD_MS` (`350` ms) tail is active so AURIX cannot hear or interrupt itself on open speakers. *Limitation:* spoken barge-in is disabled during AI speech in this mode; use `/stop` or switch to `auto`/`full_duplex` with headphones.
* **`auto`:** Runs 24→16 kHz speaker reference tracking, NLMS acoustic echo cancellation with double-talk freeze, spectral noise suppression, and WebRTC VAD; automatically falls back to half-duplex gating if AEC ERLE is below 6 dB.
* **`full_duplex`:** Runs AEC + noise suppression + VAD continuously to allow spoken user interruption while AURIX speaks.
* **Media Playback Mitigation:** When YouTube media starts playing, AURIX raises WebRTC VAD strictness (`aggressiveness=3`) or auto-mutes if `AURIX_MUTE_ON_MEDIA=true` (headphones or `/mute` are still recommended when playing loud music on speakers).

---

## Usage & Local Commands

```powershell
.\.venv\Scripts\python.exe main.py --gui
.\.venv\Scripts\python.exe main.py --gui --minimized
.\.venv\Scripts\python.exe main.py --duplex half_duplex
.\.venv\Scripts\python.exe main.py --duplex auto --browser chrome
.\.venv\Scripts\python.exe main.py --text-only
```

Local console commands while running: `/mute`, `/unmute`, `/stop`, `/status`, `/quit`.

---

## Testing & Manual Windows Verification

### Automated Offline Test Suite
Run all unit and mocked integration tests:

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

*(Automated tests mock Gemini Live WebSockets, `sounddevice` streams, `pycaw`, Win32 windows, and Playwright pages so they run safely offline without modifying your desktop state.)*

### Manual Windows Acceptance Test Procedure
With your `GEMINI_API_KEY` configured in local `.env`, run `.\.venv\Scripts\python.exe main.py` (headphones recommended for media tests) and verify each spoken request:
1. **Open YouTube:** Say *"Open YouTube"* -> verify Chrome/Edge/Brave opens `https://www.youtube.com`.
2. **Play song:** Say *"Play Believer by Imagine Dragons"* -> verify YouTube searches, opens the video, and audio plays without AURIX looping on its own voice.
3. **Pause media:** Say *"Pause the music"* -> verify YouTube video pauses and AURIX reports paused status.
4. **Volume control:** Say *"Increase the volume"* -> verify Windows master volume increases in the Windows Volume Mixer.
5. **App control:** Say *"Open Calculator and Notepad"* -> verify both launch and appear on the desktop; try *"Minimize Notepad"*.
6. **Google search:** Say *"Search Google for machine learning tutorials"* -> verify Google results open in the browser.
7. **Downloads folder:** Say *"Open the Downloads folder"* -> verify File Explorer opens your Downloads directory.
8. **Emergency stop:** Start a request and type `/stop` -> verify playback clears and ongoing tasks cancel immediately.

### Manual M4 Screen Vision & Desktop Interaction Tests
1. *"Describe what is currently on my screen"* (grant permission when AURIX asks -> verify active window summary without saving to disk).
2. *"Read the error displayed in the terminal"* -> verify terminal error is read accurately and flagged as untrusted data.
3. *"Open Calculator and enter 25 multiplied by 12"* -> verify Calculator opens and computes `300`.
4. *"Open Notepad and type a short paragraph"* -> verify Notepad opens and text is typed safely.
5. *"Open YouTube and select the second video"* -> verify second video plays.
6. *"Open WhatsApp and search for <contact>"* -> verify WhatsApp desktop (or offered web version) searches for the contact.
7. *"Prepare a WhatsApp message without sending it automatically"* -> verify message is typed in the compose field without sending.
8. *"Scroll down the active page"* -> verify active page/window scrolls down.
9. *"Identify and close a safe popup"* -> verify AURIX detects and closes the popup safely.
10. *"Stop an ongoing computer interaction"* -> type `/stop` or interrupt mid-task and verify immediate cancellation.
