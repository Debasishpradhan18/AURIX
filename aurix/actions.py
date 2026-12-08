"""Bounded local action handlers and outcome verification for AURIX."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
import subprocess
from typing import Any, Callable, Literal

from aurix.security import (
    APP_ALLOWLIST,
    PolicyError,
    resolve_workspace_path,
    validate_note_title,
)

ActionStatus = Literal["verified", "unverified", "failed", "cancelled", "approval_required"]


@dataclass(slots=True)
class ActionResult:
    """Structured tool outcome returned to the controller and Live session."""

    action_id: str
    tool_name: str
    status: ActionStatus
    ok: bool
    message: str
    evidence: dict[str, Any] = field(default_factory=dict)
    artifact_paths: list[str] = field(default_factory=list)
    error_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize into a JSON-compatible dictionary."""
        return asdict(self)


def _default_process_launcher(command: list[str]) -> int | None:
    """Launch an allowlisted desktop application without invoking a shell."""
    creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    proc = subprocess.Popen(
        command,
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )
    return proc.pid


def _default_clock() -> datetime:
    """Return current local timezone-aware datetime."""
    return datetime.now().astimezone()


class ActionExecutor:
    """Executes allowlisted local tools and verifies observable postconditions."""

    def __init__(
        self,
        workspace_dir: Path,
        *,
        process_launcher: Callable[[list[str]], int | None] | None = None,
        window_verifier: Callable[[str, int | None], bool] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.workspace_dir = Path(workspace_dir)
        self._process_launcher = process_launcher or _default_process_launcher
        self._window_verifier = window_verifier
        self._clock = clock or _default_clock

    def open_app(self, app_name: str, *, action_id: str) -> ActionResult:
        """Attempt to launch an allowlisted Windows application."""
        key = app_name.strip().lower()
        if key not in APP_ALLOWLIST:
            return ActionResult(
                action_id=action_id,
                tool_name="open_app",
                status="failed",
                ok=False,
                message=f"Refused to open '{app_name}': not in approved allowlist.",
                error_code="APP_NOT_ALLOWED",
            )

        display_name, command = APP_ALLOWLIST[key]
        try:
            pid = self._process_launcher(list(command))
        except OSError as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="open_app",
                status="failed",
                ok=False,
                message=f"Failed to launch {display_name}: {exc}",
                evidence={"command": command},
                error_code="LAUNCH_FAILED",
            )

        verified = False
        if self._window_verifier is not None:
            try:
                verified = bool(self._window_verifier(display_name, pid))
            except Exception:
                verified = False

        if verified:
            return ActionResult(
                action_id=action_id,
                tool_name="open_app",
                status="verified",
                ok=True,
                message=f"Opened {display_name} and verified its window.",
                evidence={"app": display_name, "command": command, "pid": pid, "window_verified": True},
            )

        return ActionResult(
            action_id=action_id,
            tool_name="open_app",
            status="unverified",
            ok=True,
            message=(
                f"Launch attempted for {display_name}"
                + (f" (pid {pid})" if pid is not None else "")
                + "; window visibility is not independently verified."
            ),
            evidence={"app": display_name, "command": command, "pid": pid, "window_verified": False},
        )

    def get_local_time(self, *, action_id: str) -> ActionResult:
        """Return the verified local system date, time, and timezone."""
        now = self._clock()
        tz_name = now.tzname() or "local"
        formatted = now.strftime("%I:%M:%S %p on %A, %d %B %Y")
        return ActionResult(
            action_id=action_id,
            tool_name="get_local_time",
            status="verified",
            ok=True,
            message=f"The local time is {formatted} ({tz_name}).",
            evidence={
                "iso_timestamp": now.isoformat(),
                "time_12h": now.strftime("%I:%M:%S %p"),
                "time_24h": now.strftime("%H:%M:%S"),
                "date": now.strftime("%Y-%m-%d"),
                "timezone": tz_name,
            },
        )

    def create_note(
        self,
        title: str,
        content: str,
        *,
        action_id: str,
        filename: str | None = None,
    ) -> ActionResult:
        """Create a UTF-8 text note in the approved workspace without overwriting."""
        try:
            safe_filename = filename or validate_note_title(title)
            target_path = resolve_workspace_path(self.workspace_dir, safe_filename)
        except PolicyError as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="create_note",
                status="failed",
                ok=False,
                message=exc.message,
                error_code=exc.error_code,
            )

        if target_path.exists():
            return ActionResult(
                action_id=action_id,
                tool_name="create_note",
                status="failed",
                ok=False,
                message=f"Note '{safe_filename}' already exists; refusing to overwrite.",
                artifact_paths=[str(target_path)],
                error_code="DUPLICATE_NOTE",
            )

        try:
            # Exclusive creation ('x') prevents silent overwrite on concurrent calls.
            with target_path.open("x", encoding="utf-8", newline="\n") as handle:
                handle.write(content)

            raw_bytes = target_path.read_bytes()
            verified_text = raw_bytes.decode("utf-8")
        except FileExistsError:
            return ActionResult(
                action_id=action_id,
                tool_name="create_note",
                status="failed",
                ok=False,
                message=f"Note '{safe_filename}' already exists; refusing to overwrite.",
                artifact_paths=[str(target_path)],
                error_code="DUPLICATE_NOTE",
            )
        except (OSError, UnicodeDecodeError) as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="create_note",
                status="failed",
                ok=False,
                message=f"Failed to write or verify note '{safe_filename}': {exc}",
                error_code="WRITE_FAILED",
            )

        if verified_text != content:
            return ActionResult(
                action_id=action_id,
                tool_name="create_note",
                status="failed",
                ok=False,
                message=f"Note '{safe_filename}' verification failed: disk content mismatch.",
                artifact_paths=[str(target_path)],
                error_code="VERIFICATION_FAILED",
            )

        return ActionResult(
            action_id=action_id,
            tool_name="create_note",
            status="verified",
            ok=True,
            message=f"Created and verified note '{safe_filename}' ({len(raw_bytes)} bytes).",
            evidence={
                "filename": safe_filename,
                "bytes_written": len(raw_bytes),
                "verified_match": True,
            },
            artifact_paths=[str(target_path)],
        )
