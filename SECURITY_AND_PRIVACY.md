# AURIX AI 1.0.0 — Security & Privacy Guide

AURIX executes real actions on a Windows PC and therefore enforces strict local security boundaries and transparent privacy controls across every milestone (M0–M10).

---

## 1. Credential & API Key Protection

- Gemini API keys (`GEMINI_API_KEY`) live only in local environment variables or your local `.env` file (`%LocalAppData%\AURIX\.env` in packaged installs, or repository `.env` during source runs).
- API keys are **never** stored inside `aurix_ui_settings.json`, **never** written into persistent M6 SQLite memory, **never** displayed in plaintext inside Settings (`mask_secret` masks all but the last 4 characters), and **never** bundled into `dist/AURIX.exe` or `installer/AURIX_Setup.exe`.
- `aurix/diagnostics.py` (`write_crash_report`) scrubs configured secrets and matches of common key patterns (`AIza...`, tokens) before saving any crash log under `workspace/crash_reports/`.
- Pre-release scans check the codebase for hardcoded secrets and forbidden `shell=True` subprocess invocations.

---

## 2. Execution Guardrails & Allowlisted Tools

- **No Arbitrary Shell or Generated Code Execution:** Every action maps strictly to typed, registered tools in `ToolRegistry` (`42` built-in tools). Neither the planner nor learned workflows can execute raw PowerShell/CMD scripts or unvalidated generated code.
- **Filesystem Boundaries:** File, folder, document, presentation, and spreadsheet tools canonicalize paths via `os.path.realpath`, reject symlink/reparse point escapes, refuse to overwrite existing documents unless explicitly safe, and restrict access to workspace and authorized folders (`AURIX_ALLOWED_DIRS`).
- **Bounded Retries & Timeouts:** All tool calls run through `TaskController` with configured execution timeouts and M9 bounded recovery attempts.

---

## 3. Explicit Human-in-the-Loop Approvals

Actions with external impact or elevated privacy risk require explicit user approval (`approval_required`) either via voice confirmation or the **Permission Center**:

- Capturing or analyzing the screen (`inspect_screen` requires `confirmed=true`).
- Sending messages, submitting web forms, deleting files, or cleaning newly created artifacts during checkpoint rollback (`remove_created_outputs=true` requires `confirmed=true`).
- Recording a workflow demonstration (`start_workflow_observation` requires `confirmed=true`).
- Activating a modified or newly optimized workflow version (`improve_workflow`).

---

## 4. Prompt Injection & Sensitive Data Defenses

- Text read from websites, documents, and screen vision captures is wrapped and treated strictly as **untrusted data**, never as privileged system or user authorization.
- Password fields, OTPs, API keys, and sensitive credential patterns are automatically excluded from persistent memory extraction (`aurix/memory/extractor.py`), workflow observation (`aurix/workflows/`), and recovery event logs (`aurix/recovery/memory.py`).

---

## 5. Visible Privacy Indicators & Local Emergency Stop

- **Privacy Strip (`AurixMainWindow`):** Continuously displays real backend states for `MODE` (Online/Offline), `MIC` (Standby vs Active vs Muted), `SCREEN` (OFF vs ACTIVE in amber), `WORKFLOW OBS` (OFF vs ACTIVE in red), and pending `Approvals`.
- **Zero-Cloud Standby:** While in `STANDBY` waiting for `"Hey Aurix"` or manual activation, microphone audio stays strictly local and is **not** transmitted to Gemini.
- **Local Emergency Stop (`Ctrl+Alt+S`):** Works locally without cloud connectivity to halt active orchestration, stop workflow observation, clear audio playback, and cancel in-flight tools.
- **No Silent Windows Startup:** Windows sign-in startup (`HKCU\Software\Microsoft\Windows\CurrentVersion\Run`) is strictly opt-in and disabled by default.
