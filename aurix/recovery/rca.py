"""M9.2 Root Cause Analysis correlating failure signals, context history & system health."""

from __future__ import annotations

from aurix.memory.task_context import TaskContextManager
from aurix.recovery.models import (
    FailureCategory,
    FailureSignal,
    HealthSnapshot,
    RecoveryStrategy,
    RootCauseReport,
)


class RootCauseAnalyzer:
    """Diagnoses why a step failed and recommends a safe recovery strategy."""

    def analyze(
        self,
        signal: FailureSignal,
        *,
        health: HealthSnapshot | None = None,
        context: TaskContextManager | None = None,
        prior_attempts: int = 0,
    ) -> RootCauseReport:
        factors: list[str] = []
        cat = signal.category

        # Always refuse recovery around policy or security rejections
        if signal.is_policy_block or cat == FailureCategory.POLICY_VIOLATION:
            return RootCauseReport(
                category=FailureCategory.POLICY_VIOLATION,
                root_cause=f"Operation blocked by security/policy guardrail ({signal.error_code}): {signal.message}",
                contributing_factors=["Security boundary is non-negotiable and cannot be bypassed."],
                is_recoverable=False,
                requires_user_input=False,
                recommended_strategy="ABORT_SAFELY",
                confidence=0.98,
            )

        if cat == FailureCategory.PERMISSION_REQUIRED:
            return RootCauseReport(
                category=cat,
                root_cause=f"Human confirmation is required before proceeding: {signal.message}",
                contributing_factors=["Approval policy requires explicit consent."],
                is_recoverable=True,
                requires_user_input=True,
                recommended_strategy="ASK_USER_APPROVAL",
                confidence=0.95,
            )

        # Correlate system resource pressure with timeouts / sluggish launches
        if health is not None and health.status in {"degraded", "critical"}:
            factors.extend(health.warnings)
            if cat in {FailureCategory.TIMEOUT, FailureCategory.BROWSER_ERROR, FailureCategory.APP_UNAVAILABLE}:
                if health.ram_percent >= 92.0 or health.cpu_percent >= 90.0:
                    return RootCauseReport(
                        category=FailureCategory.RESOURCE_PRESSURE,
                        root_cause=(
                            f"System resource pressure (CPU {health.cpu_percent:.0f}%, RAM {health.ram_percent:.0f}%) "
                            f"likely caused '{signal.tool_name}' to stall or fail ({signal.error_code})."
                        ),
                        contributing_factors=factors,
                        is_recoverable=prior_attempts < 2,
                        recommended_strategy="RETRY_WITH_BACKOFF" if prior_attempts == 0 else "SWITCH_ALTERNATIVE_TOOL",
                        confidence=0.82,
                    )
                if not health.live_connected and cat == FailureCategory.NETWORK_ERROR:
                    factors.append("AI / network connectivity reported offline.")

        if cat == FailureCategory.APP_UNAVAILABLE:
            web_url = signal.evidence.get("official_web_url")
            if web_url:
                factors.append(f"Official web alternative available: {web_url}")
                strategy: RecoveryStrategy = "SWITCH_ALTERNATIVE_TOOL"
                recoverable = True
            else:
                factors.append("Desktop app unavailable and no official web URL discovered.")
                strategy = "RETRY_WITH_BACKOFF" if prior_attempts < 1 else "ABORT_SAFELY"
                recoverable = prior_attempts < 1
            return RootCauseReport(
                category=cat,
                root_cause=f"Target application '{signal.tool_args.get('app_name', signal.tool_name)}' is unavailable or failed to launch.",
                contributing_factors=factors,
                is_recoverable=recoverable,
                recommended_strategy=strategy,
                confidence=0.9,
            )

        if cat == FailureCategory.FILE_NOT_FOUND:
            folder = signal.tool_args.get("folder", "unknown")
            factors.append(f"Searched or targeted folder '{folder}'.")
            return RootCauseReport(
                category=cat,
                root_cause=f"Requested file or directory was not located in '{folder}'.",
                contributing_factors=factors,
                is_recoverable=True,
                recommended_strategy="SWITCH_ALTERNATIVE_TOOL",
                confidence=0.88,
            )

        if cat == FailureCategory.FILE_CONFLICT:
            return RootCauseReport(
                category=cat,
                root_cause="Target filename already exists; AURIX never silently overwrites files.",
                contributing_factors=["No-overwrite safety rule prevented data loss."],
                is_recoverable=True,
                recommended_strategy="ADJUST_PARAMETERS",
                confidence=0.96,
            )

        if cat in {FailureCategory.UI_MISMATCH, FailureCategory.UI_ELEMENT_MISSING}:
            factors.append(f"UI target '{signal.tool_args.get('target', signal.tool_args.get('expected_window', ''))}' not active or accessible.")
            return RootCauseReport(
                category=cat,
                root_cause=f"Desktop window focus shifted or UI Automation target was unavailable ({signal.error_code}).",
                contributing_factors=factors,
                is_recoverable=True,
                recommended_strategy="RELOAD_OR_REFOCUS" if cat == FailureCategory.UI_MISMATCH else "SWITCH_ALTERNATIVE_TOOL",
                confidence=0.86,
            )

        if cat in {FailureCategory.TIMEOUT, FailureCategory.NETWORK_ERROR, FailureCategory.BROWSER_ERROR}:
            if context and context.execution_logs:
                factors.append(f"Prior step count in session: {len(context.execution_logs)}")
            strategy = "RETRY_WITH_BACKOFF" if prior_attempts == 0 else "SWITCH_ALTERNATIVE_TOOL"
            return RootCauseReport(
                category=cat,
                root_cause=f"{cat.value.replace('_', ' ').title()} encountered during '{signal.tool_name}': {signal.message}",
                contributing_factors=factors,
                is_recoverable=prior_attempts < 2,
                recommended_strategy=strategy,
                confidence=0.8,
            )

        if cat == FailureCategory.PRECONDITION_FAILED:
            return RootCauseReport(
                category=cat,
                root_cause=f"Missing or invalid prerequisite input/output: {signal.message}",
                contributing_factors=["Prerequisite step output or parameter was absent."],
                is_recoverable=False,
                requires_user_input=True,
                recommended_strategy="ABORT_SAFELY",
                confidence=0.9,
            )

        return RootCauseReport(
            category=FailureCategory.UNKNOWN,
            root_cause=signal.message or f"Step '{signal.tool_name}' failed unexpectedly.",
            contributing_factors=factors,
            is_recoverable=prior_attempts < 1,
            recommended_strategy="RETRY_WITH_BACKOFF" if prior_attempts < 1 else "ABORT_SAFELY",
            confidence=0.6,
        )
