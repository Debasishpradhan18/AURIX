"""Task controller managing state, policy checks, timeouts, idempotency, and cancellation."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from enum import Enum
import logging
from typing import TYPE_CHECKING, Any, Callable
import uuid

from aurix.actions import ActionExecutor, ActionResult
from aurix.security import ActionPolicy, PolicyError

if TYPE_CHECKING:
    from aurix.tools.registry import ToolRegistry

logger = logging.getLogger("aurix.controller")


class TaskState(str, Enum):
    """Lifecycle states for AURIX task and audio execution."""

    IDLE = "IDLE"
    LISTENING = "LISTENING"
    THINKING = "THINKING"
    EXECUTING = "EXECUTING"
    VERIFYING = "VERIFYING"
    SPEAKING = "SPEAKING"
    INTERRUPTED = "INTERRUPTED"
    MUTED = "MUTED"
    CANCELLED = "CANCELLED"
    FAILED = "FAILED"


@dataclass(slots=True)
class TaskRecord:
    """Observable execution history entry (no secrets stored)."""

    action_id: str
    tool_name: str
    status: str
    message: str


class TaskController:
    """Coordinates policy validation, bounded execution, idempotency, and cancellation."""

    def __init__(
        self,
        executor: ActionExecutor | None = None,
        *,
        registry: ToolRegistry | None = None,
        policy: ActionPolicy | None = None,
        tool_timeout_seconds: float = 10.0,
        max_concurrent_tools: int = 2,
        on_state_change: Callable[[TaskState], None] | None = None,
    ) -> None:
        self.executor = executor
        self.registry = registry
        self.policy = policy or ActionPolicy(registry=registry)
        if registry is not None:
            self.policy.attach_registry(registry)
        self.tool_timeout_seconds = tool_timeout_seconds
        self._semaphore = asyncio.Semaphore(max_concurrent_tools)
        self._on_state_change = on_state_change
        self.state: TaskState = TaskState.IDLE
        self._active_tasks: dict[str, asyncio.Task[ActionResult]] = {}
        self._completed_results: dict[str, ActionResult] = {}
        self.history: list[TaskRecord] = []
        self._stop_requested = False

    def set_state(self, new_state: TaskState) -> None:
        """Update controller state and notify any observer."""
        self.state = new_state
        if self._on_state_change is not None:
            try:
                self._on_state_change(new_state)
            except Exception:
                logger.debug("State observer raised an exception", exc_info=True)

    def clear_stop(self) -> None:
        """Reset emergency stop flag before accepting new turns."""
        self._stop_requested = False
        if self.state == TaskState.CANCELLED:
            self.set_state(TaskState.IDLE)

    def cancel_all(self) -> list[str]:
        """Immediately cancel all queued/active tool tasks without waiting on cloud."""
        self._stop_requested = True
        cancelled_ids: list[str] = []
        for action_id, task in list(self._active_tasks.items()):
            if not task.done():
                task.cancel()
                cancelled_ids.append(action_id)
        self.set_state(TaskState.CANCELLED)
        return cancelled_ids

    async def execute_tool(
        self,
        tool_name: str,
        args: dict[str, Any] | None = None,
        *,
        action_id: str | None = None,
    ) -> ActionResult:
        """Validate, deduplicate, and execute a single tool call with timeout and cancellation."""
        resolved_id = (action_id or "").strip() or f"act-{uuid.uuid4().hex[:12]}"

        if resolved_id in self._completed_results:
            prior = self._completed_results[resolved_id]
            dedup_evidence = dict(prior.evidence)
            dedup_evidence["duplicate_suppressed"] = True
            return ActionResult(
                action_id=prior.action_id,
                tool_name=prior.tool_name,
                status=prior.status,
                ok=prior.ok,
                message=prior.message,
                evidence=dedup_evidence,
                artifact_paths=list(prior.artifact_paths),
                error_code=prior.error_code,
            )

        if self._stop_requested:
            result = ActionResult(
                action_id=resolved_id,
                tool_name=tool_name,
                status="cancelled",
                ok=False,
                message="Action cancelled by local emergency stop.",
                error_code="CANCELLED",
            )
            self._record(result)
            return result

        try:
            validated = self.policy.validate_tool_call(tool_name, args)
        except PolicyError as exc:
            self.set_state(TaskState.FAILED)
            result = ActionResult(
                action_id=resolved_id,
                tool_name=str(tool_name),
                status="failed",
                ok=False,
                message=exc.message,
                error_code=exc.error_code,
            )
            self._record(result, cache_result=True)
            return result

        effective_timeout = self.tool_timeout_seconds
        if self.registry is not None:
            spec = self.registry.get(validated.name)
            if spec is not None and spec.timeout_seconds is not None:
                effective_timeout = spec.timeout_seconds

        async def _run_validated() -> ActionResult:
            async with self._semaphore:
                if self._stop_requested:
                    return ActionResult(
                        action_id=resolved_id,
                        tool_name=validated.name,
                        status="cancelled",
                        ok=False,
                        message="Action cancelled before execution.",
                        error_code="CANCELLED",
                    )
                self.set_state(TaskState.EXECUTING)

                if self.registry is not None:
                    return await self.registry.execute(validated, action_id=resolved_id)

                if self.executor is None:
                    return ActionResult(
                        action_id=resolved_id,
                        tool_name=validated.name,
                        status="failed",
                        ok=False,
                        message="No tool registry or action executor configured.",
                        error_code="NO_EXECUTOR",
                    )

                if validated.name == "open_app":
                    return await asyncio.to_thread(
                        self.executor.open_app,
                        validated.args["app_name"],
                        action_id=resolved_id,
                    )
                if validated.name == "get_local_time":
                    return await asyncio.to_thread(
                        self.executor.get_local_time,
                        action_id=resolved_id,
                    )
                if validated.name == "create_note":
                    self.set_state(TaskState.VERIFYING)
                    return await asyncio.to_thread(
                        self.executor.create_note,
                        validated.args["title"],
                        validated.args["content"],
                        action_id=resolved_id,
                        filename=validated.args["filename"],
                    )
                return ActionResult(
                    action_id=resolved_id,
                    tool_name=validated.name,
                    status="failed",
                    ok=False,
                    message=f"Unsupported tool '{validated.name}'.",
                    error_code="UNKNOWN_TOOL",
                )

        task = asyncio.create_task(_run_validated(), name=f"aurix-tool-{resolved_id}")
        self._active_tasks[resolved_id] = task
        try:
            result = await asyncio.wait_for(task, timeout=effective_timeout)
            if result.status == "failed":
                self.set_state(TaskState.FAILED)
            elif result.status == "cancelled":
                self.set_state(TaskState.CANCELLED)
            else:
                self.set_state(TaskState.IDLE)
        except asyncio.CancelledError:
            result = ActionResult(
                action_id=resolved_id,
                tool_name=validated.name,
                status="cancelled",
                ok=False,
                message="Action cancelled while running.",
                error_code="CANCELLED",
            )
            self.set_state(TaskState.CANCELLED)
        except asyncio.TimeoutError:
            task.cancel()
            result = ActionResult(
                action_id=resolved_id,
                tool_name=validated.name,
                status="failed",
                ok=False,
                message=f"Tool '{validated.name}' timed out after {effective_timeout:.1f}s.",
                error_code="TOOL_TIMEOUT",
            )
            self.set_state(TaskState.FAILED)
        except Exception as exc:  # pragma: no cover - defensive guard
            result = ActionResult(
                action_id=resolved_id,
                tool_name=validated.name,
                status="failed",
                ok=False,
                message=f"Unexpected error executing '{validated.name}': {exc}",
                error_code="EXECUTION_ERROR",
            )
            self.set_state(TaskState.FAILED)
        finally:
            self._active_tasks.pop(resolved_id, None)

        self._record(
            result,
            cache_result=(result.status not in {"cancelled", "approval_required"}),
        )
        return result

    def _record(self, result: ActionResult, *, cache_result: bool = False) -> None:
        if cache_result:
            self._completed_results[result.action_id] = result
        self.history.append(
            TaskRecord(
                action_id=result.action_id,
                tool_name=result.tool_name,
                status=result.status,
                message=result.message,
            )
        )
