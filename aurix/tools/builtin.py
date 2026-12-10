"""Factory registering all M2/M3 AURIX tools into a modular ToolRegistry."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from aurix.actions import ActionExecutor
from aurix.config import AurixConfig
from aurix.memory.manager import MemoryManager
from aurix.security import PolicyError, validate_http_url, validate_note_title
from aurix.tools.browser_tools import BrowserController
from aurix.tools.desktop_interaction import DesktopInteractionController
from aurix.tools.document_tools import DocumentController
from aurix.tools.memory_tools import MemoryToolController
from aurix.tools.registry import ToolParam, ToolRegistry, ToolSpec
from aurix.tools.recovery_tools import RecoveryToolController
from aurix.tools.system_tools import SystemController
from aurix.tools.windows_apps import WindowsAppManager
from aurix.tools.workflow_tools import WorkflowToolController
from aurix.tools.youtube_tools import YouTubeMediaController
from aurix.vision.analyzer import VisualAnalyzer
from aurix.vision.screen_capture import ScreenCaptureEngine
from aurix.vision.ui_recognition import UIRecognitionEngine
from aurix.recovery import (
    CheckpointManager,
    RecoveryMemoryStore,
    RecoveryPlanner,
    SystemHealthMonitor,
)
from aurix.workflows import (
    WorkflowExecutionEngine,
    WorkflowExtractor,
    WorkflowLearner,
    WorkflowObservationEngine,
    WorkflowStore,
)


def _validate_note_args(args: dict[str, Any]) -> dict[str, Any]:
    title = str(args["title"])
    content = str(args["content"])
    if len(content.encode("utf-8")) > 100_000:
        raise PolicyError("CONTENT_TOO_LARGE", "Note content exceeds 100,000 UTF-8 bytes.")
    filename = validate_note_title(title)
    return {"title": title, "content": content, "filename": filename}


def _validate_url_args(args: dict[str, Any]) -> dict[str, Any]:
    safe_url = validate_http_url(str(args["url"]))
    return {**args, "url": safe_url}


def create_default_registry(
    config: AurixConfig,
    *,
    action_executor: ActionExecutor | None = None,
    app_manager: WindowsAppManager | None = None,
    system_controller: SystemController | None = None,
    browser_controller: BrowserController | None = None,
    youtube_controller: YouTubeMediaController | None = None,
    desktop_controller: DesktopInteractionController | None = None,
    document_controller: DocumentController | None = None,
    memory_manager: MemoryManager | None = None,
    on_media_state_change: Callable[[bool], None] | None = None,
    on_screen_notice: Callable[[str], None] | None = None,
) -> ToolRegistry:
    """Build and populate the complete AURIX M6 ToolRegistry."""
    executor = action_executor or ActionExecutor(workspace_dir=config.workspace_dir)
    apps = app_manager or WindowsAppManager(
        app_dirs=config.app_dirs,
        cache_ttl_seconds=config.app_cache_ttl_seconds,
    )
    system = system_controller or SystemController(
        workspace_dir=config.workspace_dir,
        allowed_dirs=config.allowed_dirs,
    )
    browser = browser_controller or BrowserController(
        browser_preference=config.browser_preference,
        timeout_seconds=config.browser_timeout_seconds,
    )
    youtube = youtube_controller or YouTubeMediaController(
        browser=browser,
        on_media_state_change=on_media_state_change,
    )
    if desktop_controller is not None:
        desktop = desktop_controller
    else:
        capture_engine = ScreenCaptureEngine(
            workspace_dir=config.workspace_dir,
            on_capture_notice=on_screen_notice,
        )
        visual_analyzer = VisualAnalyzer(config=config)
        ui_recognition = UIRecognitionEngine(visual_analyzer=visual_analyzer)
        desktop = DesktopInteractionController(
            capture_engine=capture_engine,
            visual_analyzer=visual_analyzer,
            ui_recognition=ui_recognition,
            window_focuser=lambda target: apps.manage_window("focus", target=target, action_id="focus-pre").ok,
        )
    docs = document_controller or DocumentController(
        workspace_dir=config.workspace_dir,
        allowed_dirs=config.allowed_dirs,
    )

    registry = ToolRegistry()
    browser_timeout = max(config.browser_timeout_seconds, 15.0)

    # --- Application & Window Control ---
    registry.register(
        ToolSpec(
            name="open_app",
            description=(
                "Discover and open an installed Windows application (Microsoft Store apps, "
                "Start Menu shortcuts, Registry/Win32 apps, browsers, Notepad, Calculator, etc.) "
                "and verify if its window appears. If unavailable, may return an official_web_url "
                "to offer to the user."
            ),
            params=(
                ToolParam("app_name", "string", "Application name to open.", required=True),
            ),
            validator=apps.validate_open_app,
            handler=apps.open_app,
            timeout_seconds=20.0,
        )
    )
    registry.register(
        ToolSpec(
            name="list_installed_apps",
            description="Discover installed and approved Windows Store and desktop applications.",
            params=(
                ToolParam("query", "string", "Optional name filter substring.", required=False),
                ToolParam("refresh", "boolean", "Force refresh of the cached application list.", required=False),
            ),
            handler=apps.list_installed_apps,
            timeout_seconds=20.0,
        )
    )
    registry.register(
        ToolSpec(
            name="manage_window",
            description=(
                "List, focus, minimize, maximize, restore, or close a visible desktop window. "
                "Closing a window requires confirmed=true after user approval."
            ),
            params=(
                ToolParam(
                    "action",
                    "string",
                    "Window action to perform.",
                    required=True,
                    enum=("list", "focus", "minimize", "maximize", "restore", "close"),
                ),
                ToolParam("target", "string", "Window title or process name substring.", required=False),
                ToolParam("confirmed", "boolean", "Must be true only after user confirms closing.", required=False),
            ),
            handler=apps.manage_window,
            risk_level="medium",
        )
    )

    # --- Core Time & Workspace Note Tools ---
    registry.register(
        ToolSpec(
            name="get_local_time",
            description="Get the current verified local system time, date, and timezone.",
            params=(),
            handler=executor.get_local_time,
        )
    )
    registry.register(
        ToolSpec(
            name="create_note",
            description=(
                "Create a new UTF-8 text note in the approved workspace without overwriting "
                "existing files."
            ),
            params=(
                ToolParam("title", "string", "Safe note title without path separators.", required=True),
                ToolParam("content", "string", "UTF-8 text contents for the note.", required=True),
            ),
            validator=_validate_note_args,
            handler=executor.create_note,
        )
    )

    # --- System Control Tools ---
    registry.register(
        ToolSpec(
            name="control_volume",
            description="Get, increase, decrease, set (0-100), mute, or unmute Windows master speaker volume.",
            params=(
                ToolParam(
                    "action",
                    "string",
                    "Volume operation.",
                    required=True,
                    enum=("get", "set", "up", "down", "mute", "unmute"),
                ),
                ToolParam("level", "integer", "Target volume percentage (0-100) for 'set'.", required=False),
                ToolParam("step", "integer", "Percentage step (1-50, default 10) for 'up'/'down'.", required=False),
            ),
            validator=system.validate_volume_args,
            handler=system.control_volume,
        )
    )
    registry.register(
        ToolSpec(
            name="open_folder",
            description=(
                "Open an authorized Windows folder in File Explorer "
                "(workspace, desktop, documents, downloads, pictures, music, videos)."
            ),
            params=(
                ToolParam("folder", "string", "Authorized folder name or path.", required=True),
            ),
            handler=system.open_folder,
        )
    )
    registry.register(
        ToolSpec(
            name="search_files",
            description="Search for files by name inside an authorized folder.",
            params=(
                ToolParam("query", "string", "Filename substring to search for.", required=True),
                ToolParam("folder", "string", "Authorized folder to search (default: downloads).", required=False),
                ToolParam("max_results", "integer", "Maximum matches to return (1-50).", required=False),
            ),
            handler=system.search_files,
        )
    )
    registry.register(
        ToolSpec(
            name="organize_folder",
            description=(
                "Organize top-level files inside an authorized folder into subfolders (by_type or by_date) "
                "without overwriting. Previews first and requires confirmed=true before moving files."
            ),
            params=(
                ToolParam("folder", "string", "Authorized folder to organize (default: downloads).", required=False),
                ToolParam("mode", "string", "Organization mode.", required=False, enum=("by_type", "by_date")),
                ToolParam("preview_only", "boolean", "If true, preview planned moves without moving files.", required=False),
                ToolParam("confirmed", "boolean", "Must be true to move files after preview/approval.", required=False),
            ),
            handler=system.organize_folder,
            risk_level="medium",
            timeout_seconds=20.0,
        )
    )
    registry.register(
        ToolSpec(
            name="capture_screenshot",
            description=(
                "Capture a screenshot into workspace/screenshots/. "
                "Requires explicit user permission (confirmed=true)."
            ),
            params=(
                ToolParam("confirmed", "boolean", "Must be true only after user grants permission.", required=False),
                ToolParam("label", "string", "Optional short label for filename.", required=False),
            ),
            handler=system.capture_screenshot,
            risk_level="medium",
        )
    )
    registry.register(
        ToolSpec(
            name="get_system_info",
            description="Retrieve current CPU, RAM, disk, and battery usage information.",
            params=(),
            handler=system.get_system_info,
        )
    )

    # --- Browser Automation Tools (Chrome / Edge / Brave via Playwright) ---
    registry.register(
        ToolSpec(
            name="browser_open_url",
            description="Open a website URL (http/https) in Chrome, Edge, or Brave using Playwright.",
            params=(
                ToolParam("url", "string", "Website URL to open (e.g. https://www.youtube.com).", required=True),
                ToolParam(
                    "browser",
                    "string",
                    "Preferred browser.",
                    required=False,
                    enum=("auto", "chrome", "edge", "brave", "chromium"),
                ),
                ToolParam("new_tab", "boolean", "Open in a new tab if true.", required=False),
            ),
            validator=_validate_url_args,
            handler=browser.browser_open_url,
            timeout_seconds=browser_timeout,
        )
    )
    registry.register(
        ToolSpec(
            name="browser_search_google",
            description="Search Google in the browser and return top visible result titles and links.",
            params=(
                ToolParam("query", "string", "Search query.", required=True),
                ToolParam(
                    "browser",
                    "string",
                    "Preferred browser.",
                    required=False,
                    enum=("auto", "chrome", "edge", "brave", "chromium"),
                ),
                ToolParam("new_tab", "boolean", "Open search in a new tab.", required=False),
            ),
            handler=browser.browser_search_google,
            timeout_seconds=browser_timeout,
        )
    )
    registry.register(
        ToolSpec(
            name="browser_manage_tabs",
            description="List, open, switch, or close tabs in the AURIX-controlled browser.",
            params=(
                ToolParam(
                    "action",
                    "string",
                    "Tab management action.",
                    required=True,
                    enum=("list", "new", "switch", "close"),
                ),
                ToolParam("tab_index", "integer", "1-based tab number to switch or close.", required=False),
                ToolParam("title_query", "string", "Tab title or URL substring to match.", required=False),
            ),
            handler=browser.browser_manage_tabs,
            timeout_seconds=browser_timeout,
        )
    )
    registry.register(
        ToolSpec(
            name="browser_interact",
            description=(
                "Interact with visible elements on the active webpage (click, type, press_key, scroll, read_text). "
                "Sensitive actions (submit/login/pay/delete) require confirmed=true."
            ),
            params=(
                ToolParam(
                    "action",
                    "string",
                    "Interaction type.",
                    required=True,
                    enum=("click", "type", "press_key", "scroll", "read_text"),
                ),
                ToolParam("target", "string", "Visible button/link/label/placeholder text or CSS selector.", required=False),
                ToolParam("value", "string", "Text to type, key to press, or scroll direction ('up'/'down').", required=False),
                ToolParam("confirmed", "boolean", "Required true for sensitive submit/payment/login actions.", required=False),
            ),
            handler=browser.browser_interact,
            risk_level="medium",
            timeout_seconds=browser_timeout,
        )
    )

    # --- YouTube & Media Tools ---
    registry.register(
        ToolSpec(
            name="youtube_play",
            description=(
                "Search YouTube for a song or video, select the best matching result, handle "
                "autoplay, and verify playback is progressing."
            ),
            params=(
                ToolParam("query", "string", "Song, artist, or video search query.", required=True),
                ToolParam("result_index", "integer", "1-based result index to play if picking another match.", required=False),
                ToolParam(
                    "browser",
                    "string",
                    "Preferred browser.",
                    required=False,
                    enum=("auto", "chrome", "edge", "brave", "chromium"),
                ),
            ),
            handler=youtube.youtube_play,
            timeout_seconds=browser_timeout,
        )
    )
    registry.register(
        ToolSpec(
            name="youtube_control",
            description="Pause, resume, mute, unmute, adjust player volume (0-100), skip next, or inspect YouTube playback.",
            params=(
                ToolParam(
                    "action",
                    "string",
                    "Media control action.",
                    required=True,
                    enum=("pause", "resume", "mute", "unmute", "volume", "next", "status"),
                ),
                ToolParam("value", "integer", "Player volume percentage (0-100) for 'volume'.", required=False),
            ),
            handler=youtube.youtube_control,
            timeout_seconds=browser_timeout,
        )
    )

    # --- M4 Vision & Intelligent Desktop UI Interaction Tools ---
    registry.register(
        ToolSpec(
            name="inspect_screen",
            description=(
                "Capture the active window, monitor, or region in memory (requires user permission "
                "confirmed=true) and analyze visible text, errors, buttons, menus, and dialogs using Gemini."
            ),
            params=(
                ToolParam(
                    "mode",
                    "string",
                    "Capture scope (prefer active_window to minimize captured area).",
                    required=False,
                    enum=("active_window", "monitor", "region", "full_virtual"),
                ),
                ToolParam("question", "string", "What to inspect or read on screen.", required=False),
                ToolParam("monitor_index", "integer", "1-based monitor index when mode='monitor'.", required=False),
                ToolParam("confirmed", "boolean", "Must be true only after user grants screen permission.", required=False),
                ToolParam("save_to_disk", "boolean", "Save PNG only if user explicitly asked to save.", required=False),
            ),
            handler=desktop.inspect_screen,
            risk_level="medium",
            timeout_seconds=browser_timeout,
        )
    )
    registry.register(
        ToolSpec(
            name="inspect_ui_elements",
            description=(
                "Inspect accessible UI elements (buttons, inputs, checkboxes, menus, lists) in the "
                "active Windows application via UI Automation without sending a screenshot."
            ),
            params=(
                ToolParam("query", "string", "Optional element label/name filter.", required=False),
                ToolParam("element_type", "string", "Optional type filter (button, input, menu, etc.).", required=False),
                ToolParam("max_elements", "integer", "Maximum elements to return (5-80).", required=False),
            ),
            handler=desktop.inspect_ui_elements,
            timeout_seconds=12.0,
        )
    )
    registry.register(
        ToolSpec(
            name="interact_ui",
            description=(
                "Interact with visible desktop UI elements using Observe-Act-Verify (UI Automation first, "
                "coordinate fallback when needed). Supports click, double_click, right_click, type, "
                "shortcut, scroll, move, and select. Use action='type' with expected_window (e.g. "
                "'Calculator' with value='12*10=' or 'Notepad' with value='...') to enter text or "
                "calculations directly into the application and read back observed UI updates. "
                "Sensitive actions require confirmed=true."
            ),
            params=(
                ToolParam(
                    "action",
                    "string",
                    "Interaction type.",
                    required=True,
                    enum=("click", "double_click", "right_click", "type", "shortcut", "scroll", "move", "select"),
                ),
                ToolParam("target", "string", "Visible UI element label/name/automation_id.", required=False),
                ToolParam("value", "string", "Text to type (for action='type').", required=False),
                ToolParam("x", "integer", "Optional physical X coordinate fallback.", required=False),
                ToolParam("y", "integer", "Optional physical Y coordinate fallback.", required=False),
                ToolParam("expected_window", "string", "Expected active window title substring.", required=False),
                ToolParam("shortcut", "string", "Approved shortcut (e.g. ctrl+c, enter, alt+tab).", required=False),
                ToolParam("button", "string", "Mouse button.", required=False, enum=("left", "right")),
                ToolParam("delta_y", "integer", "Scroll delta (negative=down, positive=up).", required=False),
                ToolParam("confirmed", "boolean", "Required true for sensitive submit/send/delete/alt+f4 actions.", required=False),
            ),
            handler=desktop.interact_ui,
            risk_level="medium",
            timeout_seconds=browser_timeout,
        )
    )

    # --- M5 Document & Presentation Tools ---
    registry.register(
        ToolSpec(
            name="read_document",
            description=(
                "Safely read text from a .txt, .md, .csv, .json, .docx, or .pdf file inside an "
                "authorized folder (documents, downloads, desktop, workspace)."
            ),
            params=(
                ToolParam("path_or_query", "string", "Filename, path, or search substring.", required=True),
                ToolParam("folder", "string", "Authorized folder (default: documents).", required=False),
                ToolParam("max_chars", "integer", "Maximum characters to return.", required=False),
            ),
            handler=docs.read_document,
            timeout_seconds=15.0,
        )
    )
    registry.register(
        ToolSpec(
            name="create_document",
            description="Create and verify a .txt, .md, or .docx document in an authorized folder without overwriting.",
            params=(
                ToolParam("title", "string", "Safe document title.", required=True),
                ToolParam("content", "string", "Document text content.", required=True),
                ToolParam("folder", "string", "Target folder (documents, workspace, etc.).", required=False),
                ToolParam("format", "string", "File format.", required=False, enum=("txt", "md", "docx")),
            ),
            handler=docs.create_document,
            timeout_seconds=15.0,
        )
    )
    registry.register(
        ToolSpec(
            name="create_presentation",
            description=(
                "Create a verified PowerPoint (.pptx) presentation from a JSON list of slides "
                "[{\"title\": ..., \"bullets\": [...]}] and optionally open it."
            ),
            params=(
                ToolParam("title", "string", "Presentation file title.", required=True),
                ToolParam("slides_json", "string", "JSON array of slide objects with title and bullets.", required=True),
                ToolParam("folder", "string", "Target folder (default: documents).", required=False),
                ToolParam("open_after", "boolean", "Open the presentation after verifying save.", required=False),
            ),
            handler=docs.create_presentation,
            timeout_seconds=20.0,
        )
    )
    registry.register(
        ToolSpec(
            name="analyze_spreadsheet",
            description=(
                "Analyze a .csv or .xlsx spreadsheet in an authorized folder (calculate totals, averages, "
                "grouped sums) and optionally generate a verified bar, line, or pie chart PNG."
            ),
            params=(
                ToolParam("path_or_query", "string", "Spreadsheet filename or query.", required=True),
                ToolParam("folder", "string", "Authorized folder (default: documents).", required=False),
                ToolParam("metric_column", "string", "Numeric column to summarize.", required=False),
                ToolParam("group_by", "string", "Grouping category column.", required=False),
                ToolParam("generate_chart", "boolean", "Generate a chart image PNG if true.", required=False),
                ToolParam("chart_type", "string", "Chart type.", required=False, enum=("bar", "line", "pie")),
            ),
            handler=docs.analyze_spreadsheet,
            timeout_seconds=20.0,
        )
    )

    registry.register_closer(browser.close)

    # --- M6 Persistent, Episodic, Semantic & Procedural Memory Tools ---
    mem_mgr = memory_manager
    if mem_mgr is None and config.memory_enabled:
        default_rel = Path("workspace") / "aurix_memory.db"
        db_path = (
            config.workspace_dir / "aurix_memory.db"
            if config.memory_db_path == default_rel and config.workspace_dir != Path("workspace")
            else config.memory_db_path
        )
        mem_mgr = MemoryManager(
            db_path=db_path,
            secrets_to_redact=(config.api_key,) if config.api_key else (),
            max_recall=config.memory_max_recall,
        )
    if mem_mgr is not None:
        attach_memory_tools(registry, mem_mgr)
        registry.register_closer(mem_mgr.close)
    registry.memory_manager = mem_mgr  # type: ignore[attr-defined]
    return registry


def attach_memory_tools(registry: ToolRegistry, memory_manager: MemoryManager) -> None:
    """Register M6 voice-accessible persistent memory tools onto `registry`."""
    mem_tools = MemoryToolController(memory_manager)

    registry.register(
        ToolSpec(
            name="remember_information",
            description=(
                "Persistently save an authorized user preference, project detail, language choice, "
                "or explicit personal note into local long-term memory. Set confirmed=true only "
                "after user explicitly confirms saving sensitive personal details."
            ),
            params=(
                ToolParam("content", "string", "Clear summary of what to remember.", required=True),
                ToolParam(
                    "category",
                    "string",
                    "Memory category (preference, preferred_app, language, project, authorized_directory, personal_fact, frequent_task, decision, general).",
                    required=False,
                    enum=(
                        "preference",
                        "preferred_app",
                        "language",
                        "project",
                        "authorized_directory",
                        "frequent_tool",
                        "personal_fact",
                        "frequent_task",
                        "decision",
                        "general",
                    ),
                ),
                ToolParam("key", "string", "Optional normalized key for overriding conflicting preferences (e.g. preferred_browser).", required=False),
                ToolParam("confirmed", "boolean", "Must be true if saving sensitive personal info.", required=False),
                ToolParam(
                    "retention_policy",
                    "string",
                    "How long to retain this memory.",
                    required=False,
                    enum=("permanent", "long_term", "90_days", "30_days", "session"),
                ),
            ),
            handler=mem_tools.remember_information,
            timeout_seconds=10.0,
        )
    )
    registry.register(
        ToolSpec(
            name="recall_information",
            description="Recall relevant saved user facts, preferences, projects, or past interactions matching a query.",
            params=(
                ToolParam("query", "string", "What to recall.", required=True),
                ToolParam("category", "string", "Optional memory category filter.", required=False),
                ToolParam("limit", "integer", "Maximum matches to retrieve (1-20).", required=False),
            ),
            handler=mem_tools.recall_information,
            timeout_seconds=10.0,
        )
    )
    registry.register(
        ToolSpec(
            name="update_memory",
            description="Update an existing saved memory by its memory_id or matching search phrase.",
            params=(
                ToolParam("memory_id_or_query", "string", "Memory ID or search query identifying the memory to update.", required=True),
                ToolParam("new_content", "string", "Replacement memory text.", required=True),
                ToolParam("category", "string", "Optional updated category.", required=False),
                ToolParam("confirmed", "boolean", "True if updating sensitive personal info with permission.", required=False),
            ),
            handler=mem_tools.update_memory,
            timeout_seconds=10.0,
        )
    )
    registry.register(
        ToolSpec(
            name="forget_information",
            description=(
                "Delete a specific memory by memory_id or query, or clear all memories when clear_all=true "
                "and confirmed=true."
            ),
            params=(
                ToolParam("memory_id", "string", "Exact memory_id or episode_id to delete.", required=False),
                ToolParam("query", "string", "Search phrase identifying the memory to forget.", required=False),
                ToolParam("category", "string", "Optional category filter.", required=False),
                ToolParam("clear_all", "boolean", "Set true only to wipe all stored memories.", required=False),
                ToolParam("confirmed", "boolean", "Must be true when clear_all=true.", required=False),
            ),
            handler=mem_tools.forget_information,
            risk_level="medium",
            timeout_seconds=10.0,
        )
    )
    registry.register(
        ToolSpec(
            name="search_memory",
            description="Perform semantic + full-text search across long-term memories, episodic task history, and verified procedures.",
            params=(
                ToolParam("query", "string", "Search query.", required=True),
                ToolParam("include_episodes", "boolean", "Include past conversation/task summaries.", required=False),
                ToolParam("include_procedures", "boolean", "Include verified workflows.", required=False),
                ToolParam("limit", "integer", "Maximum results (1-20).", required=False),
            ),
            handler=mem_tools.search_memory,
            timeout_seconds=10.0,
        )
    )
    registry.register(
        ToolSpec(
            name="list_memories",
            description="Inspect stored persistent memories safely, optionally filtered by category.",
            params=(
                ToolParam("category", "string", "Optional category filter.", required=False),
                ToolParam("limit", "integer", "Maximum records to list (1-100).", required=False),
            ),
            handler=mem_tools.list_memories,
            timeout_seconds=10.0,
        )
    )
    registry.register(
        ToolSpec(
            name="get_task_history",
            description=(
                "Retrieve past completed tasks, conversation summaries, or project sessions "
                "(e.g., today, yesterday, last_week, or by project/query). Never auto-resumes tasks."
            ),
            params=(
                ToolParam("query", "string", "Optional keyword/topic filter.", required=False),
                ToolParam("timeframe", "string", "Optional timeframe (today, yesterday, last_week).", required=False),
                ToolParam("project_name", "string", "Optional project name filter.", required=False),
                ToolParam("limit", "integer", "Maximum episodes to return (1-20).", required=False),
            ),
            handler=mem_tools.get_task_history,
            timeout_seconds=10.0,
        )
    )
    registry.register(
        ToolSpec(
            name="retrieve_user_preferences",
            description="Retrieve saved user preferences such as preferred browser, language, save folder, apps, and projects.",
            params=(),
            handler=mem_tools.retrieve_user_preferences,
            timeout_seconds=10.0,
        )
    )


def attach_orchestrator_tools(registry: ToolRegistry, orchestrator: Any) -> None:
    """Register M5 autonomous task planning & lifecycle control tools onto `registry`."""

    async def _run_autonomous_task(objective: str, *, action_id: str) -> Any:
        from aurix.actions import ActionResult
        from aurix.orchestrator.state import OrchestratorState

        outcome = await orchestrator.handle_instruction(objective)
        status_map = {
            OrchestratorState.COMPLETED: "verified",
            OrchestratorState.AWAITING_APPROVAL: "approval_required",
            OrchestratorState.CANCELLED: "cancelled",
            OrchestratorState.PAUSED: "unverified",
            OrchestratorState.FAILED: "failed",
        }
        status = status_map.get(outcome.state, "unverified")
        return ActionResult(
            action_id=action_id,
            tool_name="run_autonomous_task",
            status=status,  # type: ignore[arg-type]
            ok=(outcome.state in {OrchestratorState.COMPLETED, OrchestratorState.PAUSED}),
            message=outcome.message,
            evidence={
                "orchestrator_state": outcome.state.value,
                "plan": outcome.plan.to_dict() if outcome.plan else None,
            },
            artifact_paths=list(outcome.artifact_paths),
        )

    async def _manage_task_execution(action: str, *, action_id: str) -> Any:
        from aurix.actions import ActionResult
        from aurix.orchestrator.state import OrchestratorState

        act = action.strip().lower()
        if act == "continue":
            outcome = await orchestrator.continue_task()
        elif act == "stop":
            msg = orchestrator.pause_task("Paused by user.")
            return ActionResult(
                action_id=action_id,
                tool_name="manage_task_execution",
                status="unverified",
                ok=True,
                message=msg,
                evidence={"orchestrator_state": orchestrator.state.value},
            )
        elif act == "cancel":
            msg = orchestrator.cancel_task()
            return ActionResult(
                action_id=action_id,
                tool_name="manage_task_execution",
                status="cancelled",
                ok=True,
                message=msg,
                evidence={"orchestrator_state": orchestrator.state.value},
            )
        elif act == "skip":
            outcome = await orchestrator.skip_current_step()
        elif act == "try_another_way":
            outcome = await orchestrator.try_another_way()
        elif act == "approve":
            outcome = await orchestrator.approve_pending(approved=True)
        elif act == "deny":
            outcome = await orchestrator.approve_pending(approved=False)
        elif act == "explain":
            msg = orchestrator.context.explain_current_state()
            return ActionResult(
                action_id=action_id,
                tool_name="manage_task_execution",
                status="verified",
                ok=True,
                message=msg,
                evidence={"orchestrator_state": orchestrator.state.value},
            )
        else:
            return ActionResult(
                action_id=action_id,
                tool_name="manage_task_execution",
                status="failed",
                ok=False,
                message=f"Unsupported task control action '{action}'.",
                error_code="INVALID_ARGUMENT",
            )

        status_map = {
            OrchestratorState.COMPLETED: "verified",
            OrchestratorState.AWAITING_APPROVAL: "approval_required",
            OrchestratorState.CANCELLED: "cancelled",
            OrchestratorState.PAUSED: "unverified",
            OrchestratorState.FAILED: "failed",
        }
        return ActionResult(
            action_id=action_id,
            tool_name="manage_task_execution",
            status=status_map.get(outcome.state, "unverified"),  # type: ignore[arg-type]
            ok=(outcome.state in {OrchestratorState.COMPLETED, OrchestratorState.PAUSED}),
            message=outcome.message,
            evidence={"orchestrator_state": outcome.state.value},
            artifact_paths=list(outcome.artifact_paths),
        )

    registry.register(
        ToolSpec(
            name="run_autonomous_task",
            description=(
                "Plan, validate, execute, verify, and dynamically replan a complex multi-step "
                "user objective (e.g., preparing a presentation, finding and summarizing a report, "
                "web research report, drafting a message, or multi-step desktop workflow)."
            ),
            params=(
                ToolParam("objective", "string", "Natural-language description of the user's goal.", required=True),
            ),
            handler=_run_autonomous_task,
            timeout_seconds=90.0,
        )
    )
    registry.register(
        ToolSpec(
            name="manage_task_execution",
            description=(
                "Control or inspect an active autonomous multi-step task: continue, stop, cancel, "
                "skip, try_another_way, approve, deny, or explain."
            ),
            params=(
                ToolParam(
                    "action",
                    "string",
                    "Task lifecycle action.",
                    required=True,
                    enum=("continue", "stop", "cancel", "skip", "try_another_way", "approve", "deny", "explain"),
                ),
            ),
            handler=_manage_task_execution,
            timeout_seconds=90.0,
        )
    )


def attach_workflow_tools(
    registry: ToolRegistry,
    orchestrator: Any,
    *,
    db_path: Path,
    workspace_dir: Path,
    allowed_dirs: tuple[Path, ...] = (),
    memory_manager: MemoryManager | None = None,
    secrets_to_redact: tuple[str, ...] = (),
    on_indicator: Callable[[str], None] | None = None,
) -> WorkflowToolController:
    """Register M7 self-learning workflow engine tools onto `registry`."""
    observer = WorkflowObservationEngine(
        secrets_to_redact=secrets_to_redact,
        on_indicator=on_indicator,
    )
    extractor = WorkflowExtractor(
        registry=registry,
        approval_policy=getattr(orchestrator, "approval_policy", None),
        secrets_to_redact=secrets_to_redact,
    )
    store = WorkflowStore(db_path, secrets_to_redact=secrets_to_redact)
    learner = WorkflowLearner(
        store,
        registry=registry,
        secrets_to_redact=secrets_to_redact,
    )
    wf_executor = WorkflowExecutionEngine(
        store,
        orchestrator,
        workspace_dir=workspace_dir,
        allowed_dirs=allowed_dirs,
    )
    ctrl = WorkflowToolController(
        observer=observer,
        extractor=extractor,
        store=store,
        learner=learner,
        executor=wf_executor,
        memory_manager=memory_manager,
    )

    orchestrator.workflow_learner = learner
    registry.workflow_observer = observer  # type: ignore[attr-defined]
    registry.workflow_store = store  # type: ignore[attr-defined]
    registry.workflow_learner = learner  # type: ignore[attr-defined]
    registry.workflow_executor = wf_executor  # type: ignore[attr-defined]
    registry.register_closer(store.close)

    registry.register(
        ToolSpec(
            name="start_workflow_observation",
            description=(
                "Start explicit, consented workflow observation with a visible status indicator to learn "
                "a user demonstration (no audio/video recording, passwords/OTPs excluded). Requires confirmed=true."
            ),
            params=(
                ToolParam("workflow_name", "string", "Name/purpose of the workflow to observe.", required=True),
                ToolParam("allowed_apps", "string", "Optional comma-separated app names to scope capture.", required=False),
                ToolParam("confirmed", "boolean", "Must be true only after explicit user consent.", required=False),
            ),
            handler=ctrl.start_workflow_observation,
            risk_level="medium",
            timeout_seconds=10.0,
        )
    )
    registry.register(
        ToolSpec(
            name="control_workflow_observation",
            description=(
                "Pause, resume, stop immediately, inspect status, or extract & save the active/observed workflow."
            ),
            params=(
                ToolParam(
                    "action",
                    "string",
                    "Observation control command.",
                    required=True,
                    enum=("pause", "resume", "stop", "status", "save"),
                ),
                ToolParam("save_name", "string", "Optional name when action='save'.", required=False),
                ToolParam("description", "string", "Optional description when action='save'.", required=False),
            ),
            handler=ctrl.control_workflow_observation,
            timeout_seconds=15.0,
        )
    )
    registry.register(
        ToolSpec(
            name="manage_workflows",
            description=(
                "List saved workflows, inspect steps/versions, delete workflows, view run history, "
                "explain why a workflow failed, or suggest/create workflows from repeated tasks."
            ),
            params=(
                ToolParam(
                    "action",
                    "string",
                    "Workflow management command.",
                    required=True,
                    enum=("list", "inspect", "delete", "history", "why_failed", "suggest", "create_from_suggestion"),
                ),
                ToolParam("workflow", "string", "Workflow name or ID (or new name for suggestion).", required=False),
                ToolParam("version", "integer", "Specific version number for inspect.", required=False),
                ToolParam("confirmed", "boolean", "Required true when creating from a repetition suggestion.", required=False),
            ),
            handler=ctrl.manage_workflows,
            timeout_seconds=15.0,
        )
    )
    registry.register(
        ToolSpec(
            name="run_workflow",
            description=(
                "Execute a saved, approved reusable workflow with optional JSON input parameters "
                "(e.g. {\"folder\": \"documents\"}). Validates preconditions, steps, and verification."
            ),
            params=(
                ToolParam("workflow", "string", "Saved workflow name or ID.", required=True),
                ToolParam("inputs_json", "string", "Optional JSON object overriding workflow parameters.", required=False),
                ToolParam("approved", "boolean", "True when user explicitly approved consequential steps.", required=False),
            ),
            handler=ctrl.run_workflow,
            timeout_seconds=90.0,
        )
    )
    registry.register(
        ToolSpec(
            name="improve_workflow",
            description=(
                "Propose user-requested workflow fixes or step optimizations, compare two versions, "
                "approve & activate a draft version, or roll back to a previous version."
            ),
            params=(
                ToolParam(
                    "action",
                    "string",
                    "Versioning/improvement action.",
                    required=True,
                    enum=("propose_fix", "optimize", "compare", "approve", "rollback"),
                ),
                ToolParam("workflow", "string", "Workflow name or ID.", required=True),
                ToolParam("feedback", "string", "Natural correction feedback for propose_fix.", required=False),
                ToolParam("target_version", "integer", "Version number for compare, approve, or rollback.", required=False),
                ToolParam("confirmed", "boolean", "Must be true to activate a new version (action='approve').", required=False),
            ),
            handler=ctrl.improve_workflow,
            timeout_seconds=15.0,
        )
    )
    return ctrl


def attach_recovery_tools(
    registry: ToolRegistry,
    orchestrator: Any,
    *,
    db_path: Path,
    workspace_dir: Path,
    allowed_dirs: tuple[Path, ...] = (),
    secrets_to_redact: tuple[str, ...] = (),
    audio_probe: Any | None = None,
    live_probe: Any | None = None,
) -> RecoveryToolController:
    """Register M9 self-correction, checkpoint rollback, recovery memory, and health tools."""
    rec_mem = RecoveryMemoryStore(db_path, secrets_to_redact=secrets_to_redact)
    cp_mgr = CheckpointManager(workspace_dir, allowed_dirs=allowed_dirs)
    health_mon = SystemHealthMonitor(
        workspace_dir=workspace_dir,
        audio_probe=audio_probe,
        db_probe=lambda: bool(rec_mem._conn is not None),
        live_probe=live_probe,
    )
    orchestrator.recovery_memory = rec_mem
    orchestrator.checkpoint_manager = cp_mgr
    orchestrator.health_monitor = health_mon
    orchestrator.recovery_planner = RecoveryPlanner(
        registry,
        orchestrator.validator,
        base_replanner=orchestrator.replanner,
        recovery_memory=rec_mem,
    )

    registry.recovery_memory = rec_mem  # type: ignore[attr-defined]
    registry.checkpoint_manager = cp_mgr  # type: ignore[attr-defined]
    registry.health_monitor = health_mon  # type: ignore[attr-defined]
    registry.register_closer(rec_mem.close)

    ctrl = RecoveryToolController(
        health_monitor=health_mon,
        checkpoint_manager=cp_mgr,
        recovery_memory=rec_mem,
        context=orchestrator.context,
    )
    registry.register(
        ToolSpec(
            name="get_system_health",
            description="Check current CPU, RAM, disk space, database, audio, and live connection health.",
            params=(),
            handler=ctrl.get_system_health,
            timeout_seconds=10.0,
        )
    )
    registry.register(
        ToolSpec(
            name="inspect_recovery_history",
            description="Inspect recent task failure root causes, recovery strategies, and outcomes.",
            params=(
                ToolParam("limit", "integer", "Maximum recovery events to return (1-100).", required=False),
            ),
            handler=ctrl.inspect_recovery_history,
            timeout_seconds=10.0,
        )
    )
    registry.register(
        ToolSpec(
            name="rollback_task_checkpoint",
            description=(
                "Safely roll back the active task to its latest verified checkpoint inside authorized folders. "
                "Removing newly created files requires confirmed=true."
            ),
            params=(
                ToolParam("checkpoint_id", "string", "Optional specific checkpoint ID.", required=False),
                ToolParam("remove_created_outputs", "boolean", "Remove partial outputs created after checkpoint.", required=False),
                ToolParam("confirmed", "boolean", "Must be true if remove_created_outputs=true.", required=False),
            ),
            handler=ctrl.rollback_task_checkpoint,
            risk_level="medium",
            timeout_seconds=15.0,
        )
    )
    return ctrl
