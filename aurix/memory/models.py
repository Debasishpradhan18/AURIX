"""Structured data models for AURIX M6 persistent, episodic, semantic, and procedural memory."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Literal


MemoryCategory = Literal[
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
]

SensitivityLevel = Literal["public", "internal", "sensitive"]
RetentionPolicy = Literal["permanent", "long_term", "90_days", "30_days", "session"]
AccessScope = Literal["agent_readable", "user_only", "restricted"]

EpisodeType = Literal[
    "conversation_summary",
    "completed_task",
    "project_session",
    "execution_outcome",
    "decision",
    "recoverable_error",
]

ExtractionClass = Literal[
    "explicit_request",
    "temporary_context",
    "stable_preference",
    "unverified_assumption",
    "sensitive_personal",
]


def utc_now_iso(now: datetime | None = None) -> str:
    """Return an ISO-8601 UTC timestamp string."""
    dt = now if now is not None else datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat()


def compute_expiry_iso(retention_policy: str, created_at: datetime | None = None) -> str | None:
    """Compute expiration ISO timestamp from a retention policy, or None if non-expiring."""
    base = created_at if created_at is not None else datetime.now(timezone.utc)
    if base.tzinfo is None:
        base = base.replace(tzinfo=timezone.utc)
    if retention_policy == "30_days":
        return (base + timedelta(days=30)).isoformat()
    if retention_policy == "90_days":
        return (base + timedelta(days=90)).isoformat()
    if retention_policy == "session":
        return (base + timedelta(hours=12)).isoformat()
    return None


@dataclass(slots=True)
class MemoryRecord:
    """Persistent long-term memory entry stored in SQLite."""

    memory_id: str
    category: str
    content: str
    source: str
    created_at: str
    updated_at: str
    confidence: float = 1.0
    sensitivity: SensitivityLevel = "internal"
    retention_policy: RetentionPolicy = "long_term"
    access_scope: AccessScope = "agent_readable"
    key: str | None = None
    expires_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "memory_id": self.memory_id,
            "category": self.category,
            "content": self.content,
            "source": self.source,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "confidence": self.confidence,
            "sensitivity": self.sensitivity,
            "retention_policy": self.retention_policy,
            "access_scope": self.access_scope,
            "key": self.key,
            "expires_at": self.expires_at,
            "metadata": dict(self.metadata),
        }


@dataclass(slots=True)
class EpisodicRecord:
    """Persistent episodic record of a conversation summary, task outcome, or project session."""

    episode_id: str
    episode_type: EpisodeType
    title: str
    summary: str
    created_at: str
    updated_at: str
    project_name: str | None = None
    objective: str | None = None
    outcome_status: str = "completed"
    decisions: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    artifact_paths: list[str] = field(default_factory=list)
    unfinished_steps: list[str] = field(default_factory=list)
    source: str = "orchestrator"
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "episode_id": self.episode_id,
            "episode_type": self.episode_type,
            "title": self.title,
            "summary": self.summary,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "project_name": self.project_name,
            "objective": self.objective,
            "outcome_status": self.outcome_status,
            "decisions": list(self.decisions),
            "errors": list(self.errors),
            "artifact_paths": list(self.artifact_paths),
            "unfinished_steps": list(self.unfinished_steps),
            "source": self.source,
            "metadata": dict(self.metadata),
        }


@dataclass(slots=True)
class ProceduralRecord:
    """Validated structured tool sequence saved for repeatable authorized workflows."""

    procedure_id: str
    name: str
    trigger_summary: str
    steps: list[dict[str, Any]]
    required_tools: list[str]
    created_at: str
    updated_at: str
    success_count: int = 1
    failure_count: int = 0
    verified: bool = True
    source: str = "verified_execution"
    last_used_at: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "procedure_id": self.procedure_id,
            "name": self.name,
            "trigger_summary": self.trigger_summary,
            "steps": [dict(step) for step in self.steps],
            "required_tools": list(self.required_tools),
            "success_count": self.success_count,
            "failure_count": self.failure_count,
            "verified": self.verified,
            "source": self.source,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "last_used_at": self.last_used_at,
            "metadata": dict(self.metadata),
        }


@dataclass(slots=True)
class ExtractionCandidate:
    """Classification output produced by intelligent memory extraction."""

    classification: ExtractionClass
    category: str
    content: str
    key: str | None = None
    confidence: float = 0.7
    sensitivity: SensitivityLevel = "internal"
    retention_policy: RetentionPolicy = "long_term"
    should_persist: bool = False
    requires_confirmation: bool = False
    reason: str = ""


@dataclass(slots=True)
class MemorySearchHit:
    """Ranked search match returned by semantic/FTS memory retrieval."""

    record_type: Literal["memory", "episode", "procedure"]
    record_id: str
    score: float
    category: str
    content: str
    source: str
    created_at: str
    updated_at: str
    confidence: float
    record: MemoryRecord | EpisodicRecord | ProceduralRecord

    def to_dict(self) -> dict[str, Any]:
        return {
            "record_type": self.record_type,
            "record_id": self.record_id,
            "score": round(float(self.score), 4),
            "category": self.category,
            "content": self.content,
            "source": self.source,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "confidence": round(float(self.confidence), 3),
        }
