"""AURIX M9 Advanced Self-Correction and Error Recovery Package."""

from aurix.recovery.checkpoints import CheckpointManager, FileBackupEntry, TaskCheckpoint
from aurix.recovery.detector import FailureDetector
from aurix.recovery.health import SystemHealthMonitor
from aurix.recovery.memory import RecoveryMemoryStore
from aurix.recovery.models import (
    FailureCategory,
    FailureSignal,
    HealthSnapshot,
    RecoveryPlan,
    RecoveryStrategy,
    RootCauseReport,
)
from aurix.recovery.planner import RecoveryPlanner
from aurix.recovery.rca import RootCauseAnalyzer

__all__ = [
    "CheckpointManager",
    "FailureCategory",
    "FailureDetector",
    "FailureSignal",
    "FileBackupEntry",
    "HealthSnapshot",
    "RecoveryMemoryStore",
    "RecoveryPlan",
    "RecoveryPlanner",
    "RecoveryStrategy",
    "RootCauseAnalyzer",
    "RootCauseReport",
    "SystemHealthMonitor",
    "TaskCheckpoint",
]
