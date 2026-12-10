# AURIX AI 1.0.0 — User Guide

**Mission:** *You speak. Aurix executes.*

---

## 1. First Launch & Modes

When launching AURIX Desktop (`AURIX.exe` or `python main.py --gui`) for the first time without a configured `GEMINI_API_KEY`, the **First-Launch Setup Wizard** opens:

- **Online Mode:** Paste your `GEMINI_API_KEY` (stored locally in `.env`), choose microphone/speaker and preferred browser, and click **Save & Launch AURIX**.
- **Offline Mode:** Check **Start in Offline Mode** to run AURIX without internet/cloud AI for local app launching, local file/spreadsheet/document tasks, persistent SQLite memory, and system health telemetry.

You can switch between Online and Offline Mode at any time in **Settings -> Operating Mode**.

---

## 2. Activating & Controlling AURIX

- **Wake Word / Standby:** Say **"Hey Aurix"** (local VAD syllable-cadence detector; zero audio sent to cloud until activated) or press **Activate**.
- **Global Keyboard Shortcuts (customizable in Settings):**
  - `Ctrl+Alt+A` — Activate AURIX from standby
  - `Ctrl+Alt+M` — Mute / unmute microphone locally
  - `Ctrl+Alt+S` — Local Emergency Stop (halts tasks & playback immediately)
- **System Tray & Floating Mini Assistant:** Closing the main window minimizes AURIX to the Windows system tray when tray mode is enabled. Toggle the compact **Floating Mini Assistant** from the sidebar or tray menu for always-on-top status and quick controls.

---

## 3. Navigating the 10 Desktop Pages

1. **Dashboard:** Central audio-reactive AI Core, live connection/microphone telemetry, CPU/RAM meters, and quick controls.
2. **AI Assistant:** Natural voice & text chat history, live audio output toggle, copy, and new conversation controls.
3. **Task Manager:** Inspect active autonomous plans, step-by-step progress, dependencies, retry counts, pause/resume/replan/cancel.
4. **Memory Manager:** Search, edit, or delete saved memories (`M6`), inspect preferences, toggle **Private Session**, or adjust retention (`30 / 90 / 365 / Permanent`).
5. **Workflow Manager:** Start/stop consented demonstrations (`M7`), run workflows with custom JSON parameters, view history, approve optimizations, or restore prior versions.
6. **Permission Center:** Review pending high-impact actions (risk level, resource, consequences) and click **Approve**, **Reject**, or **Cancel Task**.
7. **System Health:** Monitor live CPU, RAM, AURIX process RSS, disk free space, subsystem probes, Online/Offline capability boundaries, M9 recovery logs, and checkpoint rollback.
8. **Activity History:** Unified timeline of current-session tasks, M6 episodic logs, and M7 workflow execution runs.
9. **Settings:** Configure Gemini model, voice (`Puck`, `Charon`, `Kore`, `Fenrir`, `Aoede`), audio devices, wake word sensitivity, browser, language, privacy toggles, theme (`obsidian_cyan` / `midnight_violet`), reduced motion, opt-in Windows startup, and shortcuts.
10. **About AURIX:** Version `1.0.0`, platform runtime info, tool inventory summary, and security guarantees.

---

## 4. Natural Instruction Examples

- *"Open Calculator and type 25 times 12."*
- *"Open YouTube and play Believer by Imagine Dragons."*
- *"Open WhatsApp and prepare a message to Alex without sending it."*
- *"Search my workspace for the quarterly sales dataset and analyze Revenue by Region."*
- *"Create a 4-slide presentation about Python programming in Documents."*
- *"Describe what is currently on my screen."* (prompts before temporary in-memory capture)
- *"Remember that my preferred browser is Chrome."*
- *"Start learning my workflow"* -> demonstrate actions -> *"Stop observing and save this workflow."*
