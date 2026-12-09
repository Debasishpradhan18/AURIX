# AURIX Milestone M7 — Self-Learning Workflow Engine Progress Report

## Implemented Features (M7.1 – M7.7)

1. **M7.1 — Explicit Workflow Observation (`aurix/workflows/observer.py`)**
   - `WorkflowObservationEngine` requires explicit user consent (`confirmed=True`) before entering `"observing"` state.
   - Emits visible observation status indicators (`[Workflow Observer | ACTIVE]: ...` / `PAUSED` / `STOPPED`) and supports instant local/voice `pause`, `resume`, and `stop` (including via `LiveSessionManager.emergency_stop()` / `/stop`).
   - Captures structured action events only (`records_audio = False`, `records_video = False`) and enforces optional `allowed_apps` scoping so unrelated background apps are ignored.

2. **M7.2 — Structured Action Recognition (`aurix/workflows/models.py`, `aurix/workflows/observer.py`)**
   - Recognizes desktop, browser, file-system, document, spreadsheet, presentation, and media interactions as `RecognizedAction` records containing `action_id`, `application`, `action_type`, `target_element`, `parameters`, `preconditions`, `expected_result`, `timestamp`, `source`, `confidence`, and validated `tool_name`.
   - Enforces a minimum confidence threshold (`0.45`) instead of guessing low-confidence actions, and excludes passwords/OTPs/API keys/sensitive fields strictly before storage.

3. **M7.3 & M7.9 — Workflow Extraction & Controlled Optimization (`aurix/workflows/extractor.py`)**
   - Converts `ObservationSession` actions into parameterized, dependency-linked `WorkflowVersionRecord` sequences mapped strictly onto allowlisted registered tools (never arbitrary executable scripts).
   - Automatically removes adjacent noise/duplicate focus calls and extracts reusable `{{input.<param>}}` parameters (`folder`, `file`, `query`, `title`).
   - `optimize_workflow()` detects duplicate steps, redundant repeat navigation/opens, and redundant file reads before spreadsheet analysis, returning a draft version + `WorkflowDiff` requiring explicit approval before activation.

4. **M7.4 — Versioned SQLite Workflow Store (`aurix/workflows/store.py`)**
   - Stores versioned workflows, execution run diagnostics, repetitive-pattern counts, and scrubbed audit logs inside SQLite WAL alongside M6 memory (`workspace/aurix_memory.db`).

5. **M7.5 — Workflow Execution & Precondition Engine (`aurix/workflows/executor.py`)**
   - `WorkflowExecutionEngine` substitutes reusable `inputs_json` safely, verifies preconditions BEFORE running (registered tools, authorized existing directories, required input files), builds an `ExecutionPlan` validated through M5 `PlanValidator`, and runs via `OrchestrationEngine._execute_plan_loop(...)` with cancellation, pause/resume, bounded retries, approval gates, and failure explanations (`explain_last_failure`).

6. **M7.6 — Repetition Learning & Adaptive Improvement (`aurix/workflows/learner.py`)**
   - `WorkflowLearner` tracks repeated authorized workflows (`min_repetitions=2`), emits non-intrusive suggestions (*"I noticed that you repeatedly perform ... Would you like me to create a reusable workflow?"*) without auto-activating, translates user correction feedback into draft `v+1` proposals + `WorkflowDiff`, requires approval (`confirmed=True`) to activate, preserves prior versions for rollback, and cleanly deletes workflows from active retrieval.

7. **M7.7 — Domain Tools, Voice Tools & Security Integration (`aurix/tools/system_tools.py`, `aurix/tools/document_tools.py`, `aurix/tools/workflow_tools.py`, `aurix/tools/builtin.py`, `aurix/live.py`, `main.py`)**
   - Added `organize_folder` (authorized-directory non-overwriting `by_type`/`by_date` sorting with preview + `confirmed=True` gate) and `analyze_spreadsheet` (`.csv` and stdlib OOXML / `openpyxl` `.xlsx` analysis + verified Pillow `bar`/`line`/`pie` chart PNGs).
   - Registered 5 typed M7 workflow tools (`start_workflow_observation`, `control_workflow_observation`, `manage_workflows`, `run_workflow`, `improve_workflow`), bringing `ToolRegistry` to **39** tools.

## Database Changes

Added five SQLite tables to `workspace/aurix_memory.db` via `WorkflowStore._init_schema()`:
- `workflows (workflow_id, name, description, active_version, created_at, updated_at, deleted, metadata_json)`
- `workflow_versions (workflow_id, version, definition_json, approved, created_at, change_note)`
- `workflow_runs (run_id, workflow_id, version, inputs_json, status, summary, failure_reason, started_at, finished_at)`
- `workflow_pattern_counts (signature, title, occurrence_count, sample_steps_json, last_seen_at, dismissed, promoted_workflow_id)`
- `workflow_audit_log (id, event_type, workflow_id, summary, created_at)`

## Workflow Storage Format

Each version in `workflow_versions.definition_json` stores a JSON object matching `WorkflowVersionRecord.to_dict()` with: `workflow_id`, `version`, `name`, `description`, `created_at`, `updated_at`, `required_tools`, `input_parameters` (`name`, `description`, `param_type`, `default_value`, `required`), `steps` (`step_id`, `description`, `tool_name`, `tool_args`, `depends_on`, `preconditions`, `expected_outcome`, `requires_approval`, `verification_strategy`), `preconditions`, `expected_outcomes`, `permission_requirements`, `verification_strategy`, `approved`, `is_active`, `success_count`, `failure_count`, `last_error`, and `change_note`.

## Privacy & Security Safeguards

- Explicit opt-in consent (`confirmed=True`) before workflow observation begins, accompanied by a visible indicator.
- Immediate halt on `"stop"`, `control_workflow_observation("stop")`, or `/stop` (`emergency_stop()`).
- Zero microphone audio or continuous video capture during observation.
- Automatic exclusion and redaction of passwords, OTPs, PINs, API keys, and tokens during observation, parameter extraction, run input validation, and audit logging.
- Learned workflows map exclusively onto allowlisted `ToolRegistry` tools, never generate executable scripts, never bypass M5 `PlanValidator`/`ApprovalPolicy`, and never overwrite active versions without approval.

## Test Results

- **M7 Acceptance Suite (`.\.venv\Scripts\python.exe -m unittest tests.test_m7_self_learning_workflows -v`):** `4` test methods (covering Tests 1–12 and controlled optimization) ran in `3.987s` — **OK** (`0` failures, `0` errors).
- **M6 Suite (`.\.venv\Scripts\python.exe -m unittest tests.test_m6_memory_and_personalization -v`):** `10` tests ran cleanly — **OK** (`0` failures, `0` errors).
- **Full Repository Suite (`.\.venv\Scripts\python.exe -m unittest discover -s tests -v`):** `74` tests ran in `44.027s` — **`73` passed, `1` failed** (`test_app_discovery_and_launch.TestWindowsAppDiscoveryAndLaunch.test_real_windows_readonly_discovery_finds_store_and_win32_apps`, failed because live Windows `powershell.exe ... Get-StartApps` timed out after `12.0` seconds during execution).
- **CLI Configuration Check (`.\.venv\Scripts\python.exe main.py --check`):** `Configuration looks valid.` with **39** registered tools.
- **Not Run:** Live interactive voice session testing all M7 workflows via physical microphone and Gemini Live WebSocket API.

## Known Limitations & Manual Testing Procedures

- **Interactive GUI Observation Scope:** During live voice sessions, AURIX automatically observes actions performed via its registered UIA/Playwright/file/document tools cleanly; passive OS-wide mouse/keyboard capture outside AURIX-invoked actions is intentionally not enabled to avoid hidden keylogging.
- **Spreadsheet Engine:** `.xlsx` reading uses stdlib OOXML ZIP/XML parsing offline (`openpyxl` is supported automatically when installed); chart PNG generation uses installed `Pillow`.
- **Manual Voice Verification (Interactive):**
  1. Start AURIX (`.\.venv\Scripts\python.exe main.py`).
  2. Say *"Learn how I organize my Downloads folder"* -> confirm observation -> preview/confirm `organize_folder` -> say *"Save this workflow"*.
  3. Restart AURIX and say *"Show my saved workflows"* -> say *"Run Organize Downloads on Documents"* (after preparing safe sample files).
  4. Say *"Analyze my sales spreadsheet and generate a chart"*, save workflow, ask *"Your format is incorrect, use a line chart"*, compare diff, approve v2, then test rolling back to v1 or stopping observation with `/stop`.
