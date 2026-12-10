# AURIX AI 1.0.0 — System Architecture

**AURIX** (*Advanced Unified Reasoning & Intelligent eXecution*) is a modular, voice-first autonomous Windows 11 desktop agent combining real-time Gemini Live voice streaming, local wake-word standby, Windows application discovery, Playwright browser automation, permission-gated multimodal vision, autonomous task planning, persistent SQLite memory, consented workflow learning, error recovery, and a PySide6 dark desktop interface.

---

## 1. Execution Cycle

```
LISTEN -> UNDERSTAND -> PLAN -> VALIDATE -> EXECUTE -> OBSERVE -> VERIFY -> RECOVER -> RESPOND
```

- **Online Mode:** Gemini Live bidirectional voice conversation, multimodal screen analysis (`inspect_screen`), web search (`browser_search_google`), YouTube media control (`youtube_play` / `youtube_control`), and cloud-assisted intent/planning.
- **Offline Mode:** Explicitly pauses cloud Gemini Live audio/reasoning while preserving local app discovery/launch (`open_app`, `list_installed_apps`, `manage_window`), local file/document/presentation/spreadsheet tools, M6 SQLite FTS5 memory, M7 local workflow execution, local wake word / PTT, and M9 health & checkpoint telemetry. Offline Mode never simulates cloud LLM reasoning.

---

## 2. Core Subsystem Layers (`aurix/`)

| Layer | Module(s) | Responsibility |
| --- | --- | --- |
| **Configuration & Diagnostics** | `aurix/config.py`, `aurix/diagnostics.py` | Loads `.env` safely (falling back to `%LocalAppData%\AURIX\` when packaged), validates runtime parameters, and installs secret-redacted crash logging (`workspace/crash_reports/`). |
| **Voice, Audio & Wake Word** | `aurix/audio.py`, `aurix/live.py`, `aurix/wake_word.py` | Bounded 16 kHz / 24 kHz `sounddevice` streaming, WebRTC VAD, acoustic echo cancellation (AEC), noise suppression, zero-cloud standby, local wake-word / push-to-talk trigger, and Gemini Live reconnection. |
| **Security & Approvals** | `aurix/security.py`, `aurix/approvals.py` | Path canonicalization & symlink rejection, secret redaction, prompt-injection delimiters for untrusted screen/web text, and explicit approval gates (`approval_required`). |
| **Action & Tool Layer (42 Tools)** | `aurix/actions.py`, `aurix/controller.py`, `aurix/tools/*.py` | Typed allowlisted tool registry covering Windows Store/Win32 app discovery, UI Automation (`uiautomation`), Playwright browser automation, screen capture (`mss`), documents/PPTX/XLSX, memory, planning, workflows, and recovery. |
| **M5 Autonomous Planner & Orchestrator** | `aurix/planner/*.py`, `aurix/orchestrator/*.py` | Intent analysis, multi-step structured plan generation, validation, non-blocking execution (`StepExecutor`), verification, dynamic replanning, and `TaskContextManager`. |
| **M6 Persistent Memory** | `aurix/memory/*.py` | Local SQLite FTS5 long-term, episodic, and procedural memory with retention controls, private session toggle, and secret exclusion. |
| **M7 Workflow Learning** | `aurix/workflows/*.py` | Consented demonstration observer, structured action recognition, parameter/workflow extraction, versioning, and rollback. |
| **M9 Self-Correction & Health** | `aurix/recovery/*.py` | Failure detector, root-cause analyzer, recovery planner, bounded retries & alternative tools, file/task checkpoints, `SystemHealthMonitor` (`psutil`), and SQLite `RecoveryMemoryStore`. |
| **M8/M10 Desktop Interface** | `aurix/ui/*.py`, `aurix/ui/pages/*.py` | PySide6 + Qt Quick/QML desktop app (`10` pages), real-time amplitude AI core orb, tray controller, floating mini assistant, Win32 global shortcuts (`Ctrl+Alt+A`, `Ctrl+Alt+M`, `Ctrl+Alt+S`), and `FirstLaunchWizard`. |

---

## 3. Desktop UI Pages (10 Views)

1. **Dashboard (`DashboardPage`)** — Live AI Core orb + QML status pill, connection/mic/screen telemetry, CPU/RAM meters, and quick controls.
2. **AI Assistant (`ConversationPage`)** — Voice/text chat transcript, audio toggles, stop generation, copy, and new conversation.
3. **Task Manager (`TasksPage`)** — Active plan steps, statuses, retry counts, pause/resume/replan/cancel controls.
4. **Memory Manager (`MemoryManagerPage`)** — Search, edit, delete persistent memories, retention settings, private session mode, rolling summary.
5. **Workflow Manager (`WorkflowManagerPage`)** — Consented demonstration banner/controls, parameterized workflow runs, version approval & rollback.
6. **Permission Center (`PermissionsPage`)** — Displays risk level, resource, reason, and Approve / Reject / Cancel actions.
7. **System Health (`SystemHealthPage`)** — Live CPU, RAM, RSS, disk space, subsystem probes, Online/Offline capability matrix, recovery table, and checkpoint rollback.
8. **Activity History (`ActivityHistoryPage`)** — Consolidated audit view of completed/failed tasks, M6 episodes, and M7 workflow runs.
9. **Settings (`SettingsPage`)** — Model, voice, audio devices, wake word sensitivity, browser, Offline Mode, opt-in Windows startup, theme, reduced-motion, and shortcuts.
10. **About AURIX (`AboutPage`)** — Release version (`1.0.0`), platform metadata, tool count, milestone summary, and privacy guarantees.
