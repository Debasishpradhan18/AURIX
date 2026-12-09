"""AURIX M7 Self-Learning Workflow Engine package."""

from aurix.workflows.executor import WorkflowExecutionEngine
from aurix.workflows.extractor import WorkflowExtractor, compute_workflow_diff
from aurix.workflows.learner import WorkflowLearner
from aurix.workflows.models import (
    AutomationSuggestion,
    ObservationSession,
    ObservationState,
    RecognizedAction,
    WorkflowDiff,
    WorkflowParameter,
    WorkflowStepSpec,
    WorkflowVersionRecord,
)
from aurix.workflows.observer import WorkflowObservationEngine
from aurix.workflows.store import WorkflowStore

__all__ = [
    "AutomationSuggestion",
    "ObservationSession",
    "ObservationState",
    "RecognizedAction",
    "WorkflowDiff",
    "WorkflowExecutionEngine",
    "WorkflowExtractor",
    "WorkflowLearner",
    "WorkflowObservationEngine",
    "WorkflowParameter",
    "WorkflowStepSpec",
    "WorkflowStore",
    "WorkflowVersionRecord",
    "compute_workflow_diff",
]
