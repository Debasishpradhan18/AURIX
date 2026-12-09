"""M7.1 Explicit Workflow Observation Engine and M7.2 Structured Action Recognition."""

from __future__ import annotations

import json
import re
from typing import Any, Callable
import uuid

from aurix.memory.extractor import contains_secret_pattern
from aurix.memory.models import utc_now_iso
from aurix.security import redact_secrets
from aurix.workflows.models import ObservationSession, ObservationState, RecognizedAction


_SENSITIVE_FIELD_RE = re.compile(
    r"(?i)\b(password|passcode|otp|one[\s_-]?time|pin|cvv|credit\s*card|debit\s*card|"
    r"ssn|secret|api[\s_-]?key|auth[\s_-]?token|bearer|private[\s_-]?key)\b"
)

_MIN_CONFIDENCE = 0.45

# Map high-level tool calls to canonical recognized action classifications
_TOOL_ACTION_MAP: dict[str, tuple[str, str]] = {
    "open_app": ("Windows", "open_app"),
    "manage_window": ("Windows", "window_control"),
    "browser_open_url": ("Browser", "navigate"),
    "browser_search_google": ("Browser", "search"),
    "browser_manage_tabs": ("Browser", "tab_manage"),
    "browser_interact": ("Browser", "browser_interact"),
    "youtube_play": ("Browser", "play_media"),
    "youtube_control": ("Browser", "media_control"),
    "open_folder": ("FileSystem", "open_folder"),
    "search_files": ("FileSystem", "select_file"),
    "organize_folder": ("FileSystem", "organize_files"),
    "read_document": ("Document", "load_document"),
    "create_document": ("Document", "create_document"),
    "create_presentation": ("Presentation", "create_presentation"),
    "analyze_spreadsheet": ("Spreadsheet", "analyze_spreadsheet"),
    "create_note": ("Document", "create_note"),
    "interact_ui": ("DesktopUI", "ui_interact"),
    "control_volume": ("Windows", "audio_control"),
}


def _is_sensitive_payload(
    *,
    target_element: str = "",
    parameters: dict[str, Any] | None = None,
    expected_result: str = "",
) -> bool:
    """Return True if an observed interaction touches passwords, OTPs, API keys, or credentials."""
    if _SENSITIVE_FIELD_RE.search(target_element) or contains_secret_pattern(target_element):
        return True
    if contains_secret_pattern(expected_result):
        return True
    if parameters:
        serialized = json.dumps(parameters, sort_keys=True, default=str)
        if _SENSITIVE_FIELD_RE.search(serialized) or contains_secret_pattern(serialized):
            return True
    return False


class WorkflowObservationEngine:
    """Permission-gated, session-based observer recognizing structured actions (no raw audio/video)."""

    def __init__(
        self,
        *,
        secrets_to_redact: tuple[str, ...] = (),
        on_indicator: Callable[[str], None] | None = None,
        min_confidence: float = _MIN_CONFIDENCE,
    ) -> None:
        self.secrets_to_redact = secrets_to_redact
        self._on_indicator = on_indicator
        self.min_confidence = max(0.2, min(0.95, float(min_confidence)))
        self._active_session: ObservationSession | None = None
        self._last_completed_session: ObservationSession | None = None

    @property
    def active_session(self) -> ObservationSession | None:
        return self._active_session

    @property
    def last_completed_session(self) -> ObservationSession | None:
        return self._last_completed_session

    @property
    def state(self) -> ObservationState:
        if self._active_session is not None:
            return self._active_session.state
        if self._last_completed_session is not None:
            return self._last_completed_session.state
        return "idle"

    @property
    def is_observing(self) -> bool:
        return self._active_session is not None and self._active_session.state == "observing"

    def _notify(self, message: str) -> None:
        if self._on_indicator is not None:
            try:
                self._on_indicator(message)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # M7.1 Explicit Observation Controls
    # ------------------------------------------------------------------

    def start_observation(
        self,
        label: str,
        *,
        confirmed: bool = False,
        allowed_apps: tuple[str, ...] = (),
    ) -> dict[str, Any]:
        """Begin an explicitly consented workflow observation session."""
        if not confirmed:
            return {
                "ok": False,
                "approval_required": True,
                "error_code": "OBSERVATION_CONSENT_REQUIRED",
                "message": (
                    "Explicit permission is required before observing your workflow. "
                    "Only structured actions are captured (no microphone audio, continuous video, "
                    "or password fields). Ask to proceed with confirmed=true."
                ),
            }

        clean_label = redact_secrets(" ".join((label or "Custom Workflow").split()), self.secrets_to_redact)
        if not clean_label:
            clean_label = "Custom Workflow"

        if self._active_session is not None and self._active_session.state in {"observing", "paused"}:
            return {
                "ok": False,
                "error_code": "OBSERVATION_ALREADY_ACTIVE",
                "session": self._active_session.to_dict(),
                "message": (
                    f"Observation session '{self._active_session.label}' is already "
                    f"{self._active_session.state}. Stop or save it before starting another."
                ),
            }

        now_iso = utc_now_iso()
        session = ObservationSession(
            session_id=f"obs-{uuid.uuid4().hex[:10]}",
            label=clean_label[:120],
            state="observing",
            started_at=now_iso,
            updated_at=now_iso,
            allowed_apps=tuple(a.strip() for a in allowed_apps if a.strip()),
        )
        self._active_session = session
        self._notify(
            f"[Workflow Observer | ACTIVE]: Observing '{session.label}' "
            "(structured actions only; passwords excluded; no continuous audio/video). "
            "Say 'stop observing' or use /stop anytime."
        )
        return {
            "ok": True,
            "state": "observing",
            "indicator": f"OBSERVING: {session.label}",
            "session": session.to_dict(),
            "message": (
                f"Observation started for '{session.label}'. A visible indicator is active, "
                "passwords/OTPs are excluded, and you can pause or stop observation immediately anytime."
            ),
        }

    def pause_observation(self) -> dict[str, Any]:
        """Pause active workflow observation immediately."""
        if self._active_session is None or self._active_session.state != "observing":
            return {
                "ok": False,
                "error_code": "NO_ACTIVE_OBSERVATION",
                "message": "No active observation session is currently running.",
            }
        now_iso = utc_now_iso()
        self._active_session.state = "paused"
        self._active_session.paused_at = now_iso
        self._active_session.updated_at = now_iso
        self._notify(f"[Workflow Observer | PAUSED]: '{self._active_session.label}' paused.")
        return {
            "ok": True,
            "state": "paused",
            "session": self._active_session.to_dict(),
            "message": f"Paused workflow observation for '{self._active_session.label}'.",
        }

    def resume_observation(self) -> dict[str, Any]:
        """Resume a paused observation session."""
        if self._active_session is None or self._active_session.state != "paused":
            return {
                "ok": False,
                "error_code": "NO_PAUSED_OBSERVATION",
                "message": "No paused observation session to resume.",
            }
        now_iso = utc_now_iso()
        self._active_session.state = "observing"
        self._active_session.updated_at = now_iso
        self._notify(f"[Workflow Observer | ACTIVE]: Resumed observing '{self._active_session.label}'.")
        return {
            "ok": True,
            "state": "observing",
            "session": self._active_session.to_dict(),
            "message": f"Resumed observing '{self._active_session.label}'.",
        }

    def stop_observation(self) -> dict[str, Any]:
        """Stop observation immediately without losing already-captured structured actions."""
        if self._active_session is None:
            return {
                "ok": True,
                "state": "idle",
                "session": self._last_completed_session.to_dict() if self._last_completed_session else None,
                "message": "Workflow observation is already stopped.",
            }
        session = self._active_session
        now_iso = utc_now_iso()
        session.state = "stopped"
        session.stopped_at = now_iso
        session.updated_at = now_iso
        self._last_completed_session = session
        self._active_session = None
        self._notify(
            f"[Workflow Observer | STOPPED]: Stopped observing '{session.label}' "
            f"({len(session.actions)} action(s) captured)."
        )
        return {
            "ok": True,
            "state": "stopped",
            "session": session.to_dict(),
            "message": (
                f"Stopped observing '{session.label}'. Captured {len(session.actions)} structured action(s)"
                + (
                    f" (excluded {session.excluded_sensitive_count} sensitive item(s))."
                    if session.excluded_sensitive_count
                    else "."
                )
            ),
        }

    def get_status(self) -> dict[str, Any]:
        sess = self._active_session or self._last_completed_session
        return {
            "state": self.state,
            "is_observing": self.is_observing,
            "records_audio": False,
            "records_video": False,
            "session": sess.to_dict() if sess else None,
        }

    # ------------------------------------------------------------------
    # M7.2 Action Recognition & Structured Event Storage
    # ------------------------------------------------------------------

    def record_action(
        self,
        *,
        application: str,
        action_type: str,
        target_element: str,
        parameters: dict[str, Any] | None = None,
        preconditions: list[str] | None = None,
        expected_result: str = "",
        source: str = "user_demonstration",
        confidence: float = 0.9,
        tool_name: str | None = None,
    ) -> dict[str, Any]:
        """Recognize and append a structured action ONLY while consented observation is active."""
        session = self._active_session
        if session is None or session.state != "observing":
            return {
                "ok": False,
                "recorded": False,
                "error_code": "OBSERVATION_INACTIVE",
                "message": "Action ignored because workflow observation is not active.",
            }

        clean_app = redact_secrets(application.strip(), self.secrets_to_redact)
        clean_type = action_type.strip().lower()
        clean_target = redact_secrets(target_element.strip(), self.secrets_to_redact)

        # Scope check: ignore unrelated background windows if session restricted apps
        if session.allowed_apps and clean_app:
            app_l = clean_app.lower()
            if not any(allowed.lower() in app_l or app_l in allowed.lower() for allowed in session.allowed_apps):
                session.ignored_unrelated_count += 1
                session.updated_at = utc_now_iso()
                return {
                    "ok": False,
                    "recorded": False,
                    "error_code": "UNRELATED_APP_IGNORED",
                    "message": f"Ignored action from unrelated app '{clean_app}'.",
                }

        # Security privacy filter: exclude password/OTP/API-key/secret inputs strictly
        if _is_sensitive_payload(
            target_element=clean_target,
            parameters=parameters,
            expected_result=expected_result,
        ):
            session.excluded_sensitive_count += 1
            session.updated_at = utc_now_iso()
            return {
                "ok": False,
                "recorded": False,
                "excluded_sensitive": True,
                "error_code": "SENSITIVE_ACTION_EXCLUDED",
                "message": "Sensitive field/credential action excluded from workflow observation.",
            }

        conf = float(confidence)
        if not clean_type or not clean_app or conf < self.min_confidence:
            session.low_confidence_skipped_count += 1
            session.updated_at = utc_now_iso()
            return {
                "ok": False,
                "recorded": False,
                "error_code": "LOW_CONFIDENCE_ACTION",
                "message": "Could not reliably identify action; skipped instead of guessing.",
            }

        scrubbed_params: dict[str, Any] = {}
        for k, v in (parameters or {}).items():
            if isinstance(v, str):
                scrubbed_params[k] = redact_secrets(v, self.secrets_to_redact)
            else:
                scrubbed_params[k] = v

        recognized = RecognizedAction(
            action_id=f"act-{uuid.uuid4().hex[:8]}",
            application=clean_app,
            action_type=clean_type,
            target_element=clean_target or clean_app,
            parameters=scrubbed_params,
            preconditions=list(preconditions or []),
            expected_result=redact_secrets(expected_result.strip(), self.secrets_to_redact),
            timestamp=utc_now_iso(),
            source=source,
            confidence=min(1.0, max(0.0, conf)),
            tool_name=tool_name.strip() if tool_name else None,
        )
        session.actions.append(recognized)
        session.updated_at = recognized.timestamp
        return {
            "ok": True,
            "recorded": True,
            "action": recognized.to_dict(),
            "total_actions": len(session.actions),
        }

    def observe_tool_event(
        self,
        tool_name: str,
        args: dict[str, Any],
        *,
        result_ok: bool,
        result_message: str = "",
        source: str = "tool_event",
    ) -> dict[str, Any]:
        """Automatically translate a verified registered tool execution into a RecognizedAction during active observation."""
        if not self.is_observing:
            return {"ok": False, "recorded": False, "error_code": "OBSERVATION_INACTIVE"}
        if not result_ok:
            return {"ok": False, "recorded": False, "error_code": "FAILED_ACTION_NOT_RECORDED"}
        if tool_name.startswith(("start_workflow", "control_workflow", "manage_workflows", "improve_workflow")):
            return {"ok": False, "recorded": False, "error_code": "META_TOOL_SKIPPED"}

        app, act_type = _TOOL_ACTION_MAP.get(tool_name, ("AURIX", tool_name))
        target = str(
            args.get("app_name")
            or args.get("target")
            or args.get("path_or_query")
            or args.get("url")
            or args.get("folder")
            or args.get("title")
            or args.get("query")
            or tool_name
        )
        if tool_name == "interact_ui" and args.get("expected_window"):
            app = str(args["expected_window"])

        preconditions: list[str] = []
        if "folder" in args and args["folder"]:
            preconditions.append(f"Authorized folder '{args['folder']}' is accessible")
        if "expected_window" in args and args["expected_window"]:
            preconditions.append(f"Window '{args['expected_window']}' is open")
        if "app_name" in args and args["app_name"]:
            preconditions.append(f"Application '{args['app_name']}' is installed")

        return self.record_action(
            application=app,
            action_type=act_type,
            target_element=target,
            parameters=dict(args),
            preconditions=preconditions,
            expected_result=result_message[:240],
            source=source,
            confidence=0.95,
            tool_name=tool_name,
        )
