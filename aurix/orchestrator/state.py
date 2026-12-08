"""Orchestrator lifecycle states and voice progress update payloads."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class OrchestratorState(str, Enum):
    """High-level state machine for autonomous M5 task orchestration."""

    IDLE = "IDLE"
    PLANNING = "PLANNING"
    VALIDATING = "VALIDATING"
    RUNNING = "RUNNING"
    PAUSED = "PAUSED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    REPLANNING = "REPLANNING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


@dataclass(frozen=True, slots=True)
class ProgressUpdate:
    """Natural-language progress event emitted for voice/UI presentation."""

    state: OrchestratorState
    message: str
    plan_id: str = ""
    step_id: str = ""
