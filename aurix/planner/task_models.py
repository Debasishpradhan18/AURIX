"""Structured data models for autonomous M5 execution plans and steps."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


RiskLevel = Literal["low", "medium", "high"]
StepStatus = Literal[
    "pending",
    "ready",
    "running",
    "completed",
    "failed",
    "skipped",
    "cancelled",
    "approval_required",
    "replanned",
]
PlanStatus = Literal[
    "draft",
    "validated",
    "running",
    "paused",
    "awaiting_approval",
    "completed",
    "failed",
    "cancelled",
]


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    """Bounded retry configuration for a single plan step."""

    max_retries: int = 1
    backoff_seconds: float = 0.25
    retryable_error_codes: tuple[str, ...] = (
        "TOOL_TIMEOUT",
        "BROWSER_NAVIGATION_FAILED",
        "YOUTUBE_FAILED",
        "UIA_UNAVAILABLE",
    )


@dataclass(slots=True)
class PlanStep:
    """Single validated, verifiable step inside an ExecutionPlan."""

    step_id: str
    description: str
    tool_name: str
    tool_args: dict[str, Any] = field(default_factory=dict)
    depends_on: list[str] = field(default_factory=list)
    preconditions: list[str] = field(default_factory=list)
    expected_outcome: str = ""
    risk_level: RiskLevel = "low"
    requires_approval: bool = False
    approved: bool = False
    timeout_seconds: float = 20.0
    retry_policy: RetryPolicy = field(default_factory=RetryPolicy)
    status: StepStatus = "pending"
    attempts: int = 0
    spoken_progress: str = ""
    result_summary: str = ""
    result_evidence: dict[str, Any] = field(default_factory=dict)
    artifact_paths: list[str] = field(default_factory=list)
    error_code: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "description": self.description,
            "tool_name": self.tool_name,
            "tool_args": dict(self.tool_args),
            "depends_on": list(self.depends_on),
            "preconditions": list(self.preconditions),
            "expected_outcome": self.expected_outcome,
            "risk_level": self.risk_level,
            "requires_approval": self.requires_approval,
            "approved": self.approved,
            "timeout_seconds": self.timeout_seconds,
            "status": self.status,
            "attempts": self.attempts,
            "result_summary": self.result_summary,
            "artifact_paths": list(self.artifact_paths),
            "error_code": self.error_code,
        }


@dataclass(slots=True)
class ExecutionPlan:
    """Structured multi-step execution plan generated for a user objective."""

    plan_id: str
    objective: str
    intent_category: str
    steps: list[PlanStep] = field(default_factory=list)
    status: PlanStatus = "draft"
    missing_info: list[str] = field(default_factory=list)
    unsupported_reason: str | None = None
    estimated_seconds: float = 0.0
    replan_count: int = 0
    max_replans: int = 2
    notes: list[str] = field(default_factory=list)

    def get_step(self, step_id: str) -> PlanStep | None:
        for step in self.steps:
            if step.step_id == step_id:
                return step
        return None

    def next_ready_step(self) -> PlanStep | None:
        """Return the first pending step whose dependencies are completed or skipped."""
        completed_ids = {s.step_id for s in self.steps if s.status in {"completed", "skipped"}}
        for step in self.steps:
            if step.status == "approval_required":
                return step
            if step.status == "pending":
                if all(dep in completed_ids for dep in step.depends_on):
                    return step
        return None

    def to_dict(self) -> dict[str, Any]:
        return {
            "plan_id": self.plan_id,
            "objective": self.objective,
            "intent_category": self.intent_category,
            "status": self.status,
            "missing_info": list(self.missing_info),
            "unsupported_reason": self.unsupported_reason,
            "estimated_seconds": self.estimated_seconds,
            "replan_count": self.replan_count,
            "steps": [s.to_dict() for s in self.steps],
            "notes": list(self.notes),
        }
