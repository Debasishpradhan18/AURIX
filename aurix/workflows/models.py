"""Structured data models for AURIX M7 self-learning workflow observation, extraction, versioning, and execution."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from aurix.memory.models import utc_now_iso


ObservationState = Literal["idle", "observing", "paused", "stopped"]


@dataclass(slots=True)
class RecognizedAction:
    """Single recognized computer/tool action captured during authorized observation."""

    action_id: str
    application: str
    action_type: str
    target_element: str
    parameters: dict[str, Any] = field(default_factory=dict)
    preconditions: list[str] = field(default_factory=list)
    expected_result: str = ""
    timestamp: str = field(default_factory=utc_now_iso)
    source: str = "user_demonstration"
    confidence: float = 0.9
    tool_name: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "action_id": self.action_id,
            "application": self.application,
            "action_type": self.action_type,
            "target_element": self.target_element,
            "parameters": dict(self.parameters),
            "preconditions": list(self.preconditions),
            "expected_result": self.expected_result,
            "timestamp": self.timestamp,
            "source": self.source,
            "confidence": round(float(self.confidence), 3),
            "tool_name": self.tool_name,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "RecognizedAction":
        return cls(
            action_id=str(data.get("action_id", "")),
            application=str(data.get("application", "")),
            action_type=str(data.get("action_type", "")),
            target_element=str(data.get("target_element", "")),
            parameters=dict(data.get("parameters") or {}),
            preconditions=list(data.get("preconditions") or []),
            expected_result=str(data.get("expected_result", "")),
            timestamp=str(data.get("timestamp") or utc_now_iso()),
            source=str(data.get("source", "user_demonstration")),
            confidence=float(data.get("confidence", 0.9)),
            tool_name=data.get("tool_name"),
        )


@dataclass(slots=True)
class ObservationSession:
    """Explicit, user-authorized workflow demonstration recording session."""

    session_id: str
    label: str
    state: ObservationState = "observing"
    started_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)
    paused_at: str | None = None
    stopped_at: str | None = None
    allowed_apps: tuple[str, ...] = ()
    actions: list[RecognizedAction] = field(default_factory=list)
    excluded_sensitive_count: int = 0
    ignored_unrelated_count: int = 0
    low_confidence_skipped_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "label": self.label,
            "state": self.state,
            "started_at": self.started_at,
            "updated_at": self.updated_at,
            "paused_at": self.paused_at,
            "stopped_at": self.stopped_at,
            "allowed_apps": list(self.allowed_apps),
            "action_count": len(self.actions),
            "actions": [a.to_dict() for a in self.actions],
            "excluded_sensitive_count": self.excluded_sensitive_count,
            "ignored_unrelated_count": self.ignored_unrelated_count,
            "low_confidence_skipped_count": self.low_confidence_skipped_count,
        }


@dataclass(slots=True)
class WorkflowParameter:
    """Reusable parameterized input for a learned workflow."""

    name: str
    description: str
    param_type: str = "string"
    default_value: Any = None
    required: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "param_type": self.param_type,
            "default_value": self.default_value,
            "required": self.required,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WorkflowParameter":
        return cls(
            name=str(data.get("name", "")),
            description=str(data.get("description", "")),
            param_type=str(data.get("param_type", "string")),
            default_value=data.get("default_value"),
            required=bool(data.get("required", False)),
        )


@dataclass(slots=True)
class WorkflowStepSpec:
    """Single validated, parameterized, verifiable step inside a learned workflow."""

    step_id: str
    description: str
    tool_name: str
    tool_args: dict[str, Any] = field(default_factory=dict)
    depends_on: list[str] = field(default_factory=list)
    preconditions: list[str] = field(default_factory=list)
    expected_outcome: str = ""
    requires_approval: bool = False
    verification_strategy: str = "verify_tool_result"

    def to_dict(self) -> dict[str, Any]:
        return {
            "step_id": self.step_id,
            "description": self.description,
            "tool_name": self.tool_name,
            "tool_args": dict(self.tool_args),
            "depends_on": list(self.depends_on),
            "preconditions": list(self.preconditions),
            "expected_outcome": self.expected_outcome,
            "requires_approval": self.requires_approval,
            "verification_strategy": self.verification_strategy,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WorkflowStepSpec":
        return cls(
            step_id=str(data.get("step_id", "")),
            description=str(data.get("description", "")),
            tool_name=str(data.get("tool_name", "")),
            tool_args=dict(data.get("tool_args") or {}),
            depends_on=list(data.get("depends_on") or []),
            preconditions=list(data.get("preconditions") or []),
            expected_outcome=str(data.get("expected_outcome", "")),
            requires_approval=bool(data.get("requires_approval", False)),
            verification_strategy=str(data.get("verification_strategy", "verify_tool_result")),
        )


@dataclass(slots=True)
class WorkflowVersionRecord:
    """Versioned reusable workflow stored with full metadata, approvals, and execution history."""

    workflow_id: str
    version: int
    name: str
    description: str
    created_at: str
    updated_at: str
    required_tools: list[str] = field(default_factory=list)
    input_parameters: list[WorkflowParameter] = field(default_factory=list)
    steps: list[WorkflowStepSpec] = field(default_factory=list)
    preconditions: list[str] = field(default_factory=list)
    expected_outcomes: list[str] = field(default_factory=list)
    permission_requirements: list[str] = field(default_factory=list)
    verification_strategy: str = "step_postconditions_and_artifacts"
    trigger_phrases: list[str] = field(default_factory=list)
    approved: bool = True
    is_active: bool = True
    source: str = "learned_demonstration"
    success_count: int = 0
    failure_count: int = 0
    last_error: str | None = None
    change_note: str = "Initial version"
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "version": int(self.version),
            "name": self.name,
            "description": self.description,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "required_tools": list(self.required_tools),
            "input_parameters": [p.to_dict() for p in self.input_parameters],
            "steps": [s.to_dict() for s in self.steps],
            "preconditions": list(self.preconditions),
            "expected_outcomes": list(self.expected_outcomes),
            "permission_requirements": list(self.permission_requirements),
            "verification_strategy": self.verification_strategy,
            "trigger_phrases": list(self.trigger_phrases),
            "approved": bool(self.approved),
            "is_active": bool(self.is_active),
            "source": self.source,
            "success_count": int(self.success_count),
            "failure_count": int(self.failure_count),
            "last_error": self.last_error,
            "change_note": self.change_note,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "WorkflowVersionRecord":
        return cls(
            workflow_id=str(data["workflow_id"]),
            version=int(data.get("version", 1)),
            name=str(data.get("name", "")),
            description=str(data.get("description", "")),
            created_at=str(data.get("created_at") or utc_now_iso()),
            updated_at=str(data.get("updated_at") or utc_now_iso()),
            required_tools=list(data.get("required_tools") or []),
            input_parameters=[
                WorkflowParameter.from_dict(p) for p in (data.get("input_parameters") or [])
            ],
            steps=[WorkflowStepSpec.from_dict(s) for s in (data.get("steps") or [])],
            preconditions=list(data.get("preconditions") or []),
            expected_outcomes=list(data.get("expected_outcomes") or []),
            permission_requirements=list(data.get("permission_requirements") or []),
            verification_strategy=str(
                data.get("verification_strategy", "step_postconditions_and_artifacts")
            ),
            trigger_phrases=list(data.get("trigger_phrases") or []),
            approved=bool(data.get("approved", True)),
            is_active=bool(data.get("is_active", True)),
            source=str(data.get("source", "learned_demonstration")),
            success_count=int(data.get("success_count", 0)),
            failure_count=int(data.get("failure_count", 0)),
            last_error=data.get("last_error"),
            change_note=str(data.get("change_note", "")),
            metadata=dict(data.get("metadata") or {}),
        )


@dataclass(slots=True)
class WorkflowDiff:
    """Structured comparison between two versions of a workflow."""

    workflow_id: str
    from_version: int
    to_version: int
    summary: str
    added_steps: list[dict[str, Any]] = field(default_factory=list)
    removed_steps: list[dict[str, Any]] = field(default_factory=list)
    modified_steps: list[dict[str, Any]] = field(default_factory=list)
    parameter_changes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "workflow_id": self.workflow_id,
            "from_version": self.from_version,
            "to_version": self.to_version,
            "summary": self.summary,
            "added_steps": list(self.added_steps),
            "removed_steps": list(self.removed_steps),
            "modified_steps": list(self.modified_steps),
            "parameter_changes": list(self.parameter_changes),
        }


@dataclass(slots=True)
class AutomationSuggestion:
    """Suggestion triggered when repeated authorized user behavior is detected."""

    pattern_signature: str
    title: str
    occurrence_count: int
    sample_tools: list[str]
    suggested_prompt: str
    steps: list[WorkflowStepSpec] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "pattern_signature": self.pattern_signature,
            "title": self.title,
            "occurrence_count": self.occurrence_count,
            "sample_tools": list(self.sample_tools),
            "suggested_prompt": self.suggested_prompt,
            "steps": [s.to_dict() for s in self.steps],
        }
