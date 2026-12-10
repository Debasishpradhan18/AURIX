"""M9.1 Failure Detection classifying tool failures, timeouts, verification misses & stalls."""

from __future__ import annotations

from typing import TYPE_CHECKING

from aurix.actions import ActionResult
from aurix.planner.task_models import PlanStep
from aurix.recovery.models import FailureCategory, FailureSignal

if TYPE_CHECKING:
    from aurix.orchestrator.verifier import VerificationOutcome


_POLICY_ERROR_CODES: frozenset[str] = frozenset(
    {
        "UNKNOWN_TOOL",
        "APP_NOT_ALLOWED",
        "PATH_TRAVERSAL",
        "JUNCTION_ESCAPE",
        "DISALLOWED_FOLDER",
        "UNSAFE_URL",
        "INVALID_SCHEME",
        "LOCAL_ADDRESS_BLOCKED",
        "BLOCKED_EXECUTABLE",
        "SHORTCUT_BLOCKED",
        "POLICY_BLOCKED",
    }
)


class FailureDetector:
    """Inspects ActionResult and VerificationOutcome to detect and classify execution failures."""

    def detect(
        self,
        step: PlanStep,
        result: ActionResult,
        *,
        verification: VerificationOutcome | None = None,
        elapsed_seconds: float = 0.0,
    ) -> FailureSignal | None:
        """Return a structured FailureSignal if execution/verification failed, else None."""
        failed = (not result.ok) or result.status == "failed" or (
            verification is not None and not verification.passed
        )
        if not failed:
            return None

        err = (result.error_code or "").strip().upper()
        msg = (verification.summary if (verification and not verification.passed) else result.message) or ""
        lower_msg = msg.lower()

        category = self._classify(err, lower_msg, step.tool_name)
        is_policy_block = err in _POLICY_ERROR_CODES or category == FailureCategory.POLICY_VIOLATION

        return FailureSignal(
            step_id=step.step_id,
            tool_name=step.tool_name,
            tool_args=dict(step.tool_args),
            category=category,
            error_code=err or "EXECUTION_FAILED",
            message=msg,
            elapsed_seconds=float(elapsed_seconds),
            evidence=dict(result.evidence),
            is_policy_block=is_policy_block,
        )

    @staticmethod
    def _classify(err: str, lower_msg: str, tool_name: str) -> FailureCategory:
        if err in _POLICY_ERROR_CODES:
            return FailureCategory.POLICY_VIOLATION
        if err in {"TOOL_TIMEOUT", "TIMEOUT"} or "timed out" in lower_msg or "timeout" in lower_msg:
            return FailureCategory.TIMEOUT
        if err in {"CONFIRMATION_REQUIRED", "OBSERVATION_CONSENT_REQUIRED"} or "permission" in lower_msg:
            return FailureCategory.PERMISSION_REQUIRED
        if err in {"APP_NOT_INSTALLED", "APP_NOT_DISCOVERED", "LAUNCH_FAILED"}:
            return FailureCategory.APP_UNAVAILABLE
        if err in {"WINDOW_MISMATCH"}:
            return FailureCategory.UI_MISMATCH
        if err in {"ELEMENT_NOT_FOUND", "UIA_UNAVAILABLE"}:
            return FailureCategory.UI_ELEMENT_MISSING
        if err in {"FILE_NOT_FOUND", "FOLDER_NOT_FOUND", "EMPTY_SPREADSHEET"} or "no matching files" in lower_msg:
            return FailureCategory.FILE_NOT_FOUND
        if err in {"DUPLICATE_FILE", "DUPLICATE_NOTE"} or "already exists" in lower_msg:
            return FailureCategory.FILE_CONFLICT
        if err in {"MISSING_DEPENDENCY_OUTPUT", "INVALID_ARGUMENT"}:
            return FailureCategory.PRECONDITION_FAILED
        if any(tok in err for tok in ("NETWORK", "CONNECTION", "OFFLINE")) or any(
            tok in lower_msg for tok in ("network", "err_internet_disconnected", "connection refused", "timed out resolving", "dns")
        ):
            return FailureCategory.NETWORK_ERROR
        if err in {"BROWSER_NAVIGATION_FAILED", "YOUTUBE_FAILED", "AUTOPLAY_BLOCKED"} or tool_name.startswith(
            ("browser_", "youtube_")
        ):
            return FailureCategory.BROWSER_ERROR
        return FailureCategory.UNKNOWN
