"""Thread-safe backend-to-GUI event bridge and canonical 11-state AI Core state mapping."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable

from aurix.audio import AudioState
from aurix.controller import TaskState
from aurix.memory.models import utc_now_iso
from aurix.orchestrator.state import OrchestratorState


class CoreVisualState(str, Enum):
    """Supported Central AI Core animation states backed by real AURIX activity."""

    OFFLINE = "OFFLINE"
    STANDBY = "STANDBY"
    LISTENING = "LISTENING"
    THINKING = "THINKING"
    SPEAKING = "SPEAKING"
    EXECUTING = "EXECUTING"
    LEARNING = "LEARNING"
    WAITING_FOR_APPROVAL = "WAITING_FOR_APPROVAL"
    INTERRUPTED = "INTERRUPTED"
    MUTED = "MUTED"
    ERROR = "ERROR"


@dataclass(slots=True)
class UiEvent:
    """Structured event pushed from async AURIX backend to desktop UI."""

    kind: str
    message: str = ""
    payload: dict[str, Any] = field(default_factory=dict)
    timestamp: str = field(default_factory=utc_now_iso)


def derive_core_state(
    *,
    connected: bool,
    standby: bool,
    muted: bool,
    audio_state: AudioState,
    task_state: TaskState,
    orchestrator_state: OrchestratorState,
    workflow_observing: bool,
    awaiting_approval: bool,
    has_error: bool,
) -> CoreVisualState:
    """Derive exact Central AI Core visual state strictly from real backend states."""
    if has_error or task_state == TaskState.FAILED:
        return CoreVisualState.ERROR
    if awaiting_approval or orchestrator_state == OrchestratorState.AWAITING_APPROVAL:
        return CoreVisualState.WAITING_FOR_APPROVAL
    if workflow_observing:
        return CoreVisualState.LEARNING
    if orchestrator_state in {
        OrchestratorState.PLANNING,
        OrchestratorState.VALIDATING,
        OrchestratorState.RUNNING,
        OrchestratorState.REPLANNING,
    } or task_state in {TaskState.EXECUTING, TaskState.VERIFYING}:
        return CoreVisualState.EXECUTING
    if audio_state == AudioState.SPEAKING or task_state == TaskState.SPEAKING:
        return CoreVisualState.SPEAKING
    if audio_state == AudioState.THINKING or task_state == TaskState.THINKING:
        return CoreVisualState.THINKING
    if audio_state == AudioState.INTERRUPTED or task_state == TaskState.INTERRUPTED:
        return CoreVisualState.INTERRUPTED
    if muted or audio_state == AudioState.MUTED or task_state == TaskState.MUTED:
        return CoreVisualState.MUTED
    if not connected and not standby:
        return CoreVisualState.OFFLINE
    if standby:
        return CoreVisualState.STANDBY
    if audio_state == AudioState.LISTENING or task_state == TaskState.LISTENING:
        return CoreVisualState.LISTENING
    return CoreVisualState.STANDBY if standby else (CoreVisualState.LISTENING if connected else CoreVisualState.OFFLINE)


class UiEventBus:
    """Non-blocking pub-sub bridge from AURIX backend workers to GUI listeners."""

    def __init__(self) -> None:
        self._listeners: list[Callable[[UiEvent], None]] = []

    def subscribe(self, fn: Callable[[UiEvent], None]) -> None:
        if fn not in self._listeners:
            self._listeners.append(fn)

    def unsubscribe(self, fn: Callable[[UiEvent], None]) -> None:
        if fn in self._listeners:
            self._listeners.remove(fn)

    def emit(self, kind: str, message: str = "", **payload: Any) -> None:
        evt = UiEvent(kind=kind, message=message, payload=payload)
        for listener in list(self._listeners):
            try:
                listener(evt)
            except Exception:
                pass
