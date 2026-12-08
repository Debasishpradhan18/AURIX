"""Factory registering all M2/M3 AURIX tools into a modular ToolRegistry."""

from __future__ import annotations

from typing import Any, Callable

from aurix.actions import ActionExecutor
from aurix.config import AurixConfig
from aurix.security import PolicyError, validate_http_url, validate_note_title
from aurix.tools.browser_tools import BrowserController
from aurix.tools.desktop_interaction import DesktopInteractionController
from aurix.tools.registry import ToolParam, ToolRegistry, ToolSpec
from aurix.tools.system_tools import SystemController
from aurix.tools.windows_apps import WindowsAppManager
from aurix.tools.youtube_tools import YouTubeMediaController
from aurix.vision.analyzer import VisualAnalyzer
from aurix.vision.screen_capture import ScreenCaptureEngine
from aurix.vision.ui_recognition import UIRecognitionEngine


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
    on_media_state_change: Callable[[bool], None] | None = None,
    on_screen_notice: Callable[[str], None] | None = None,
) -> ToolRegistry:
    """Build and populate the complete AURIX M4 ToolRegistry."""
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

    registry.register_closer(browser.close)
    return registry
