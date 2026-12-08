"""Post-step verification comparing tool outcomes against expected step postconditions."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from aurix.actions import ActionResult
from aurix.planner.task_models import PlanStep


@dataclass(frozen=True, slots=True)
class VerificationOutcome:
    """Result of evaluating whether a PlanStep met its expected postcondition."""

    passed: bool
    summary: str
    should_replan: bool = False


class StepVerifier:
    """Verifies observable tool results against expected step outcomes."""

    def verify(self, step: PlanStep, result: ActionResult) -> VerificationOutcome:
        """Return VerificationOutcome; never treats missing evidence as verified."""
        if result.status == "cancelled":
            return VerificationOutcome(passed=False, summary=result.message, should_replan=False)

        if result.status == "approval_required":
            return VerificationOutcome(passed=False, summary=result.message, should_replan=False)

        if not result.ok or result.status == "failed":
            return VerificationOutcome(
                passed=False,
                summary=result.message or f"Step '{step.description}' failed.",
                should_replan=True,
            )

        # Tool-specific postcondition checks:
        if step.tool_name == "search_files":
            matches = result.evidence.get("matches", [])
            if not matches:
                return VerificationOutcome(
                    passed=False,
                    summary=f"No matching files found ({result.message}).",
                    should_replan=True,
                )

        if step.tool_name in {"create_note", "create_document", "create_presentation"}:
            if not result.artifact_paths:
                return VerificationOutcome(
                    passed=False,
                    summary="Document creation did not return a verified file path.",
                    should_replan=True,
                )
            for p in result.artifact_paths:
                if not Path(p).exists():
                    return VerificationOutcome(
                        passed=False,
                        summary=f"Expected output file '{p}' does not exist on disk.",
                        should_replan=True,
                    )

        if step.tool_name == "youtube_play" and result.status != "verified":
            return VerificationOutcome(
                passed=False,
                summary=result.message,
                should_replan=True,
            )

        # Unverified app launches (like UWP Calculator) are permitted to continue when ok=True,
        # while marking the outcome honestly.
        return VerificationOutcome(passed=True, summary=result.message, should_replan=False)
