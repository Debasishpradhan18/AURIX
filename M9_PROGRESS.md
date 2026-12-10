# AURIX Milestone M9 — Advanced Self-Correction and Error Recovery Progress Report

## Pre-M9 Codebase Integration Inventory (M0–M8 Verified Available)

Before writing M9 modules, the repository was inspected directly:
- **M0–M2:** `aurix/config.py`, `aurix/security.py`, `aurix/actions.py`, `aurix/controller.py`, `aurix/audio.py`, `aurix/dsp.py`, `aurix/live.py`.
- **M3:** `aurix/tools/registry.py`, `windows_apps.py`, `system_tools.py`, `browser_tools.py`, `youtube_tools.py`.
- **M4:** `aurix/vision/screen_capture.py`, `analyzer.py`, `ui_recognition.py`, `aurix/tools/desktop_interaction.py`.
- **M5:** `aurix/planner/*`, `aurix/orchestrator/*`, `aurix/approvals.py`, `aurix/tools/document_tools.py`.
- **M6:** `aurix/memory/*`, `aurix/tools/memory_tools.py`.
- **M7:** `aurix/workflows/*`, `aurix/tools/workflow_tools.py`.
- **M8:** `aurix/wake_word.py`, `aurix/ui/*` (`backend_bridge.py`, `events.py`, `main_window.py`, `mini_assistant.py`, `tray.py`, `pages/*`, `settings_store.py`, `shortcuts.py`).

## Implemented Features (M9.1 – M9.8)

1. **M9.1 — Failure Detection (`aurix/recovery/models.py`, `aurix/recovery/detector.py`)**
   - `FailureDetector` classifies failures across `ActionResult` and `VerificationOutcome` into canonical categories (`TIMEOUT`, `NETWORK_ERROR`, `APP_UNAVAILABLE`, `UI_MISMATCH`, `UI_ELEMENT_MISSING`, `FILE_NOT_FOUND`, `FILE_CONFLICT`, `PERMISSION_REQUIRED`, `PRECONDITION_FAILED`, `RESOURCE_PRESSURE`, `BROWSER_ERROR`, `POLICY_VIOLATION`, `UNKNOWN`) and explicitly tags policy/security denials (`is_policy_block=True`).

2. **M9.2 — Root Cause Analysis (`aurix/recovery/rca.py`)**
   - `RootCauseAnalyzer` correlates failure signals with `TaskContextManager` execution logs and `SystemHealthMonitor` telemetry (e.g., classifying high CPU/RAM pressure timeouts as `RESOURCE_PRESSURE`) and marks `POLICY_VIOLATION` as strictly non-recoverable (`ABORT_SAFELY`).

3. **M9.3 & M9.4 — Intelligent Recovery Planning, Bounded Retry & Alternative Tools (`aurix/recovery/planner.py`)**
   - `RecoveryPlanner` checks plan-level recovery caps (`max_plan_recoveries=3`), consults `RecoveryMemoryStore` to rank previously successful recovery tools, schedules bounded exponential-backoff retries for transient failures, and proposes validated alternative `PlanStep`s (fallback browser engine on Playwright timeout, `read_document` fallback on spreadsheet errors, alternate authorized folder search, window refocus via `manage_window`, official web app fallback, and versioned non-overwriting file names) validated through M5 `PlanValidator`.

4. **M9.5 — Task Checkpoints and Safe Rollback (`aurix/recovery/checkpoints.py`)**
   - `CheckpointManager` captures deep snapshots of `ExecutionPlan` steps, `TaskContextManager.step_outputs`, `referenced_objects`, and authorized file backups in `workspace/.aurix_checkpoints/<plan_id>/` prior to step execution.
   - Supports verified rollback restoring backed-up files inside authorized directories only, and gated cleanup of newly created partial outputs (`remove_created_outputs=True` requires explicit `confirmed=True`).

5. **M9.6 — System Health Monitoring (`aurix/recovery/health.py`)**
   - `SystemHealthMonitor` checks CPU %, RAM %, free disk GB, AURIX RSS MB, audio status, SQLite DB readiness, and Gemini Live connectivity, reporting `healthy`, `degraded`, or `critical` with actionable warnings.

6. **M9.7 — Recovery Memory (`aurix/recovery/memory.py`)**
   - `RecoveryMemoryStore` persists failure/RCA/recovery attempt outcomes and pattern success/failure counts into `workspace/aurix_memory.db` (`recovery_events`, `recovery_patterns`) with automatic secret redaction.

7. **M9.8 — Integration, Security & Voice/UI Exposure (`aurix/orchestrator/engine.py`, `aurix/tools/recovery_tools.py`, `aurix/tools/builtin.py`, `aurix/ui/backend_bridge.py`, `aurix/ui/pages/dashboard_page.py`, `aurix/config.py`, `main.py`)**
   - Wired M9 detection, RCA, health checks, checkpoints, bounded retries, and recovery memory into `OrchestrationEngine._execute_plan_loop`.
   - Registered 3 typed tools (`get_system_health`, `inspect_recovery_history`, `rollback_task_checkpoint`), bringing total registered tools to **42**.
   - Surfaced live system health status in the M8 Dashboard UI.

## Modified / Added Files

- `aurix/recovery/__init__.py`, `aurix/recovery/models.py`, `aurix/recovery/detector.py`, `aurix/recovery/rca.py`, `aurix/recovery/planner.py`, `aurix/recovery/checkpoints.py`, `aurix/recovery/health.py`, `aurix/recovery/memory.py`
- `aurix/tools/recovery_tools.py`, `aurix/tools/builtin.py`
- `aurix/orchestrator/engine.py`, `aurix/ui/backend_bridge.py`, `aurix/ui/pages/dashboard_page.py`, `aurix/config.py`, `main.py`
- `tests/test_m9_self_correction_and_recovery.py`, `README.md`, `M9_PROGRESS.md`

## Database Changes

Added two SQLite tables to `workspace/aurix_memory.db` via `RecoveryMemoryStore._init_schema()`:
- `recovery_events (id, plan_id, step_id, tool_name, error_code, category, root_cause, recovery_strategy, recovery_tool, success, duration_ms, created_at)`
- `recovery_patterns (pattern_key, category, tool_name, error_code, recovery_strategy, recovery_tool, success_count, failure_count, last_used_at)`

## Security Safeguards

- `FailureDetector` + `RootCauseAnalyzer` + `RecoveryPlanner` treat all security/policy rejections (`PATH_TRAVERSAL`, `JUNCTION_ESCAPE`, `UNKNOWN_TOOL`, `BLOCKED_EXECUTABLE`, `UNSAFE_URL`, etc.) as strictly non-recoverable (`replan_count=0`, `ABORT_SAFELY`).
- `CheckpointManager` rejects symlinks/junctions, enforces authorized directory boundaries and a `25 MB` per-file backup limit, and requires `confirmed=True` before deleting partial created artifacts during rollback.
- `RecoveryMemoryStore` scrubs secrets and redacts credential patterns before SQLite persistence.

## Actual Test Results

- **M3 & M9 Targeted Suite (`.\.venv\Scripts\python.exe -m unittest tests.test_m3_execution_engine tests.test_m9_self_correction_and_recovery -v`):**
  - `11` tests (`6` M3 + `5` M9) passed — **OK** (`0` failures, `0` errors).
- **Full Repository Suite (`.\.venv\Scripts\python.exe -m unittest discover -s tests -v`):**
  - `82` tests ran in `41.066s` — **`81` passed, `1` failed**:
    - `FAIL`: `test_app_discovery_and_launch.TestWindowsAppDiscoveryAndLaunch.test_real_windows_readonly_discovery_finds_store_and_win32_apps` timed out waiting `12.0` seconds on live Windows `powershell.exe ... Get-StartApps` in this environment.
    - All M0–M2, M3 mocked, M4, M5, M6, M7, M8, and M9 (`5/5`) tests passed.
- **Configuration Check (`.\.venv\Scripts\python.exe main.py --check`):**
  - `Configuration looks valid.` with **42** registered tools (`get_system_health`, `inspect_recovery_history`, `rollback_task_checkpoint` present).
- **Not Run:** Interactive live desktop voice testing of M9 recovery, health checks, and checkpoint rollbacks against real Gemini Live sessions (pending manual verification before any M10 work).

## Manual Verification Procedure (Before M10)

1. Run `.\.venv\Scripts\python.exe main.py --gui` or `.\.venv\Scripts\python.exe main.py`.
2. Ask *"Check system health"* (`get_system_health`) and confirm Dashboard displays matching status (`HEALTHY` / `DEGRADED`).
3. Trigger a safe failure (e.g., unavailable desktop app with an official web URL, or duplicate note name) and verify AURIX diagnoses the root cause, switches safely without bypassing policy, and records the recovery in `inspect_recovery_history`.
4. Test `rollback_task_checkpoint` after a multi-step file workflow and confirm original state restores cleanly.
