"""Single-step executor bridging ExecutionPlan steps to TaskController with template resolution & retries."""

from __future__ import annotations

import asyncio
from typing import Any

from aurix.actions import ActionResult
from aurix.controller import TaskController
from aurix.memory.task_context import TaskContextManager
from aurix.planner.task_models import PlanStep


class StepExecutor:
    """Resolves dynamic step arguments, enforces approvals/timeouts/retries, and invokes TaskController."""

    def __init__(self, controller: TaskController) -> None:
        self.controller = controller

    async def execute_step(
        self,
        plan_id: str,
        step: PlanStep,
        context: TaskContextManager,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> ActionResult:
        """Execute a validated PlanStep with bounded retries and duplicate-action protection."""
        if cancel_event is not None and cancel_event.is_set():
            return ActionResult(
                action_id=f"{plan_id}:{step.step_id}:cancelled",
                tool_name=step.tool_name,
                status="cancelled",
                ok=False,
                message="Step cancelled before execution.",
                error_code="CANCELLED",
            )

        resolved_args = context.resolve_args(step.tool_args)
        if step.approved and not resolved_args.get("confirmed"):
            spec = self.controller.registry.get(step.tool_name) if self.controller.registry else None
            if spec is not None and any(p.name == "confirmed" for p in spec.params):
                resolved_args["confirmed"] = True

        # Check for unresolved template placeholders before calling tool.
        for key, val in resolved_args.items():
            if isinstance(val, str) and "{{" in val and "}}" in val:
                return ActionResult(
                    action_id=f"{plan_id}:{step.step_id}:unresolved",
                    tool_name=step.tool_name,
                    status="failed",
                    ok=False,
                    message=f"Could not resolve prerequisite output for argument '{key}': {val}",
                    error_code="MISSING_DEPENDENCY_OUTPUT",
                )

        max_attempts = 1 + max(0, int(step.retry_policy.max_retries))
        last_result: ActionResult | None = None

        for attempt in range(1, max_attempts + 1):
            if cancel_event is not None and cancel_event.is_set():
                return ActionResult(
                    action_id=f"{plan_id}:{step.step_id}:cancelled",
                    tool_name=step.tool_name,
                    status="cancelled",
                    ok=False,
                    message="Step cancelled during execution.",
                    error_code="CANCELLED",
                )

            step.attempts += 1
            # Unique action_id per attempt; completed steps are never re-executed on resume.
            action_id = f"{plan_id}:{step.step_id}:a{step.attempts}"

            orig_timeout = self.controller.tool_timeout_seconds
            self.controller.tool_timeout_seconds = step.timeout_seconds
            try:
                result = await self.controller.execute_tool(
                    step.tool_name,
                    resolved_args,
                    action_id=action_id,
                )
            finally:
                self.controller.tool_timeout_seconds = orig_timeout

            last_result = result
            if result.ok or result.status in {"cancelled", "approval_required"}:
                return result

            if (
                attempt < max_attempts
                and (result.error_code or "") in step.retry_policy.retryable_error_codes
            ):
                await asyncio.sleep(step.retry_policy.backoff_seconds)
                continue
            break

        assert last_result is not None
        return last_result
