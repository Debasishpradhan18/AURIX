"""Main M5 autonomous Observe-Plan-Validate-Act-Verify-Replan orchestration engine."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
from typing import Any, Callable

from aurix.approvals import ApprovalPolicy
from aurix.controller import TaskController
from aurix.memory.manager import MemoryManager
from aurix.memory.task_context import TaskContextManager
from aurix.orchestrator.executor import StepExecutor
from aurix.orchestrator.state import OrchestratorState, ProgressUpdate
from aurix.orchestrator.verifier import StepVerifier
from aurix.planner.intent import IntentAnalyzer
from aurix.planner.planner import TaskPlanner
from aurix.planner.replanner import DynamicReplanner
from aurix.planner.task_models import ExecutionPlan, PlanStep
from aurix.planner.validator import PlanValidator
from aurix.tools.registry import ToolRegistry


@dataclass(slots=True)
class OrchestrationOutcome:
    """Final or intermediate result returned by OrchestrationEngine."""

    state: OrchestratorState
    message: str
    plan: ExecutionPlan | None = None
    artifact_paths: list[str] = field(default_factory=list)
    awaiting_approval_step: PlanStep | None = None
    automation_suggestion: dict[str, Any] | None = None


class OrchestrationEngine:
    """Coordinates planning, validation, execution, verification, replanning, and voice progress."""

    def __init__(
        self,
        registry: ToolRegistry,
        controller: TaskController,
        *,
        intent_analyzer: IntentAnalyzer | None = None,
        planner: TaskPlanner | None = None,
        validator: PlanValidator | None = None,
        replanner: DynamicReplanner | None = None,
        context: TaskContextManager | None = None,
        approval_policy: ApprovalPolicy | None = None,
        memory_manager: MemoryManager | None = None,
        workflow_learner: Any | None = None,
        on_progress: Callable[[ProgressUpdate], None] | None = None,
    ) -> None:
        self.registry = registry
        self.controller = controller
        self.approval_policy = approval_policy or ApprovalPolicy()
        self.intent_analyzer = intent_analyzer or IntentAnalyzer()
        self.planner = planner or TaskPlanner(registry)
        self.validator = validator or PlanValidator(registry, approval_policy=self.approval_policy)
        self.replanner = replanner or DynamicReplanner(registry, self.validator)
        self.context = context or TaskContextManager()
        self.memory_manager = memory_manager
        self.workflow_learner = workflow_learner
        self.executor = StepExecutor(controller)
        self.verifier = StepVerifier()
        self._on_progress = on_progress

        self.state: OrchestratorState = OrchestratorState.IDLE
        self._pause_event = asyncio.Event()
        self._cancel_event = asyncio.Event()
        self._tried_signatures: set[tuple[str, str]] = set()

    def _emit(self, state: OrchestratorState, message: str, *, plan_id: str = "", step_id: str = "") -> None:
        self.state = state
        if self._on_progress is not None:
            try:
                self._on_progress(
                    ProgressUpdate(state=state, message=message, plan_id=plan_id, step_id=step_id)
                )
            except Exception:
                pass

    def pause_task(self, reason: str = "Paused by user request.") -> str:
        """Pause ongoing execution safely so the user can continue later."""
        self._pause_event.set()
        self.controller.cancel_all()
        plan = self.context.active_plan
        if plan is not None and plan.status == "running":
            plan.status = "paused"
            for step in plan.steps:
                if step.status == "running":
                    step.status = "pending"
        self.context.paused_reason = reason
        self._emit(OrchestratorState.PAUSED, reason, plan_id=plan.plan_id if plan else "")
        return self.context.explain_current_state()

    def cancel_task(self) -> str:
        """Cancel the current autonomous task completely."""
        self._cancel_event.set()
        self.controller.cancel_all()
        plan = self.context.active_plan
        if plan is not None:
            plan.status = "cancelled"
            for step in plan.steps:
                if step.status in {"pending", "running", "approval_required"}:
                    step.status = "cancelled"
        self._emit(OrchestratorState.CANCELLED, "Task cancelled.", plan_id=plan.plan_id if plan else "")
        return "Current task has been cancelled."

    async def handle_instruction(self, instruction: str) -> OrchestrationOutcome:
        """Understand a natural instruction (new task, follow-up, or control directive) and act."""
        self.context.record_turn("user", instruction)
        active_obj = self.context.active_plan.objective if self.context.active_plan else None
        intent = self.intent_analyzer.analyze(instruction, active_objective=active_obj)

        if intent.control_action == "stop":
            msg = self.pause_task("Stopped on user request.")
            return OrchestrationOutcome(state=self.state, message=msg, plan=self.context.active_plan)

        if intent.control_action == "cancel":
            msg = self.cancel_task()
            return OrchestrationOutcome(state=self.state, message=msg, plan=self.context.active_plan)

        if intent.control_action == "explain":
            msg = self.context.explain_current_state()
            return OrchestrationOutcome(state=self.state, message=msg, plan=self.context.active_plan)

        if intent.control_action == "continue":
            return await self.continue_task()

        if intent.control_action == "skip":
            return await self.skip_current_step()

        if intent.control_action == "replan":
            return await self.try_another_way()

        return await self.start_new_objective(instruction)

    async def start_new_objective(self, instruction: str) -> OrchestrationOutcome:
        """Analyze intent, build a plan, validate it, and execute the Observe-Act-Verify loop."""
        self._pause_event.clear()
        self._cancel_event.clear()
        self.controller.clear_stop()
        self._tried_signatures.clear()

        self._emit(OrchestratorState.PLANNING, f"Planning how to handle: {instruction}")
        active_obj = self.context.active_plan.objective if self.context.active_plan else None
        intent = self.intent_analyzer.analyze(instruction, active_objective=active_obj)
        memory_hints: dict[str, Any] | None = None
        if self.memory_manager is not None:
            memory_hints = await self.memory_manager.get_planner_context_async(instruction)
        plan = (
            self.planner.create_plan(intent, memory_hints=memory_hints)
            if memory_hints is not None
            else self.planner.create_plan(intent)
        )

        if plan.unsupported_reason:
            self.context.set_plan(plan)
            self._emit(OrchestratorState.FAILED, plan.unsupported_reason, plan_id=plan.plan_id)
            return OrchestrationOutcome(state=self.state, message=plan.unsupported_reason, plan=plan)

        if plan.missing_info:
            plan.status = "paused"
            self.context.set_plan(plan)
            msg = f"I need a bit more detail before starting: please provide {', '.join(plan.missing_info)}."
            self._emit(OrchestratorState.PAUSED, msg, plan_id=plan.plan_id)
            return OrchestrationOutcome(state=self.state, message=msg, plan=plan)

        self._emit(OrchestratorState.VALIDATING, "Validating execution plan and safety rules.", plan_id=plan.plan_id)
        report = self.validator.validate(plan)
        if not report.valid:
            msg = "Plan validation failed: " + "; ".join(report.errors)
            self._emit(OrchestratorState.FAILED, msg, plan_id=plan.plan_id)
            return OrchestrationOutcome(state=self.state, message=msg, plan=plan)

        self.context.set_plan(plan)
        return await self._execute_plan_loop(plan)

    async def continue_task(self) -> OrchestrationOutcome:
        """Resume a paused or approved plan from the exact next pending step."""
        plan = self.context.active_plan
        if plan is None:
            return OrchestrationOutcome(
                state=OrchestratorState.IDLE,
                message="There is no paused task to continue.",
            )
        if plan.status in {"completed", "cancelled"}:
            return OrchestrationOutcome(
                state=OrchestratorState.IDLE,
                message=f"The previous task '{plan.objective}' is already {plan.status}.",
                plan=plan,
            )

        self._pause_event.clear()
        self._cancel_event.clear()
        self.controller.clear_stop()
        self.context.paused_reason = None
        return await self._execute_plan_loop(plan)

    async def approve_pending(self, *, approved: bool = True) -> OrchestrationOutcome:
        """Grant or deny approval for a step currently in `approval_required`."""
        plan = self.context.active_plan
        if plan is None:
            return OrchestrationOutcome(state=OrchestratorState.IDLE, message="No active task awaiting approval.")

        target_step = next((s for s in plan.steps if s.status == "approval_required"), None)
        if target_step is None:
            return OrchestrationOutcome(state=self.state, message="No step is awaiting approval.", plan=plan)

        if not approved:
            target_step.status = "cancelled"
            plan.status = "cancelled"
            self._emit(OrchestratorState.CANCELLED, f"Cancelled '{target_step.description}' per user.", plan_id=plan.plan_id)
            return OrchestrationOutcome(state=self.state, message="Action not approved; task stopped.", plan=plan)

        target_step.approved = True
        target_step.status = "pending"
        return await self.continue_task()

    async def skip_current_step(self) -> OrchestrationOutcome:
        """Skip the next pending/failed step and continue with remaining compatible steps."""
        plan = self.context.active_plan
        if plan is None:
            return OrchestrationOutcome(state=OrchestratorState.IDLE, message="No active task to skip a step in.")

        step = next((s for s in plan.steps if s.status in {"failed", "approval_required", "pending"}), None)
        if step is None:
            return OrchestrationOutcome(state=self.state, message="No remaining step to skip.", plan=plan)

        step.status = "skipped"
        step.result_summary = "Skipped by user."
        self._emit(OrchestratorState.RUNNING, f"Skipped step: {step.description}.", plan_id=plan.plan_id, step_id=step.step_id)
        return await self.continue_task()

    async def try_another_way(self) -> OrchestrationOutcome:
        """Trigger dynamic replanning on the most recent failed step and resume."""
        plan = self.context.active_plan
        if plan is None:
            return OrchestrationOutcome(state=OrchestratorState.IDLE, message="No active task to replan.")

        failed_step = next((s for s in reversed(plan.steps) if s.status == "failed"), None)
        if failed_step is None:
            return await self.continue_task()

        from aurix.actions import ActionResult
        synthetic_res = ActionResult(
            action_id=f"{plan.plan_id}:{failed_step.step_id}:fail",
            tool_name=failed_step.tool_name,
            status="failed",
            ok=False,
            message=failed_step.result_summary,
            evidence=failed_step.result_evidence,
            error_code=failed_step.error_code,
        )
        alt = self.replanner.create_alternative_step(
            plan,
            failed_step,
            synthetic_res,
            tried_signatures=self._tried_signatures,
        )
        if alt is None:
            return OrchestrationOutcome(
                state=OrchestratorState.FAILED,
                message=f"Could not find another safe alternative for '{failed_step.description}'.",
                plan=plan,
            )

        plan.replan_count += 1
        failed_step.status = "replanned"
        idx = plan.steps.index(failed_step)
        plan.steps.insert(idx + 1, alt)
        return await self.continue_task()

    async def _execute_plan_loop(self, plan: ExecutionPlan) -> OrchestrationOutcome:
        plan.status = "running"
        self._emit(OrchestratorState.RUNNING, f"Executing plan: {plan.objective}", plan_id=plan.plan_id)

        while not self._cancel_event.is_set() and not self._pause_event.is_set():
            step = plan.next_ready_step()
            if step is None:
                break

            decision = self.approval_policy.evaluate_step(step)
            if decision.requires_approval and not step.approved:
                step.status = "approval_required"
                plan.status = "awaiting_approval"
                msg = f"Confirmation needed: {decision.reason or step.description}"
                self._emit(OrchestratorState.AWAITING_APPROVAL, msg, plan_id=plan.plan_id, step_id=step.step_id)
                return OrchestrationOutcome(
                    state=OrchestratorState.AWAITING_APPROVAL,
                    message=msg,
                    plan=plan,
                    awaiting_approval_step=step,
                )

            step.status = "running"
            self._emit(
                OrchestratorState.RUNNING,
                step.spoken_progress or step.description,
                plan_id=plan.plan_id,
                step_id=step.step_id,
            )

            sig = (step.tool_name, json.dumps(step.tool_args, sort_keys=True, default=str))
            self._tried_signatures.add(sig)

            result = await self.executor.execute_step(
                plan.plan_id,
                step,
                self.context,
                cancel_event=self._cancel_event,
            )

            if self._cancel_event.is_set() or result.status == "cancelled":
                if self._pause_event.is_set():
                    step.status = "pending"
                    plan.status = "paused"
                    return OrchestrationOutcome(
                        state=OrchestratorState.PAUSED,
                        message=self.context.explain_current_state(),
                        plan=plan,
                    )
                step.status = "cancelled"
                plan.status = "cancelled"
                self._emit(OrchestratorState.CANCELLED, "Task cancelled.", plan_id=plan.plan_id, step_id=step.step_id)
                return OrchestrationOutcome(state=OrchestratorState.CANCELLED, message="Task cancelled.", plan=plan)

            if result.status == "approval_required":
                step.status = "approval_required"
                plan.status = "awaiting_approval"
                self._emit(OrchestratorState.AWAITING_APPROVAL, result.message, plan_id=plan.plan_id, step_id=step.step_id)
                return OrchestrationOutcome(
                    state=OrchestratorState.AWAITING_APPROVAL,
                    message=result.message,
                    plan=plan,
                    awaiting_approval_step=step,
                )

            verification = self.verifier.verify(step, result)
            step.result_summary = verification.summary
            step.result_evidence = dict(result.evidence)
            step.artifact_paths = list(result.artifact_paths)
            step.error_code = result.error_code
            self.context.record_step_result(step.step_id, result)

            if verification.passed:
                step.status = "completed"
                continue

            # Verification failed -> attempt dynamic replanning if allowed.
            step.status = "failed"
            self._emit(
                OrchestratorState.REPLANNING,
                f"Step '{step.description}' failed ({verification.summary}); checking alternatives.",
                plan_id=plan.plan_id,
                step_id=step.step_id,
            )
            alt = self.replanner.create_alternative_step(
                plan,
                step,
                result,
                tried_signatures=self._tried_signatures,
            )
            if alt is not None:
                plan.replan_count += 1
                step.status = "replanned"
                idx = plan.steps.index(step)
                # Re-point downstream dependencies from failed step to alt step so chain continues!
                for later in plan.steps[idx + 1 :]:
                    if step.step_id in later.depends_on:
                        later.depends_on = [alt.step_id if d == step.step_id else d for d in later.depends_on]
                plan.steps.insert(idx + 1, alt)
                continue

            plan.status = "failed"
            msg = f"Task stopped at '{step.description}': {verification.summary}"
            self._emit(OrchestratorState.FAILED, msg, plan_id=plan.plan_id, step_id=step.step_id)
            await self._record_plan_outcome(plan, msg, [])
            return OrchestrationOutcome(state=OrchestratorState.FAILED, message=msg, plan=plan)

        if self._pause_event.is_set():
            plan.status = "paused"
            msg = self.context.explain_current_state()
            await self._record_plan_outcome(plan, msg, [])
            return OrchestrationOutcome(
                state=OrchestratorState.PAUSED,
                message=msg,
                plan=plan,
            )
        if self._cancel_event.is_set():
            plan.status = "cancelled"
            await self._record_plan_outcome(plan, "Task cancelled.", [])
            return OrchestrationOutcome(state=OrchestratorState.CANCELLED, message="Task cancelled.", plan=plan)

        plan.status = "completed"
        artifacts: list[str] = []
        completed_summaries: list[str] = []
        for s in plan.steps:
            if s.status == "completed":
                if s.result_summary:
                    completed_summaries.append(s.result_summary)
                artifacts.extend(s.artifact_paths)

        final_msg = completed_summaries[-1] if completed_summaries else f"Completed: {plan.objective}."
        self._emit(OrchestratorState.COMPLETED, final_msg, plan_id=plan.plan_id)
        self.context.record_turn("assistant", final_msg)
        suggestion_dict = await self._record_plan_outcome(plan, final_msg, artifacts)
        return OrchestrationOutcome(
            state=OrchestratorState.COMPLETED,
            message=final_msg,
            plan=plan,
            artifact_paths=artifacts,
            automation_suggestion=suggestion_dict,
        )

    async def _record_plan_outcome(
        self,
        plan: ExecutionPlan,
        summary: str,
        artifacts: list[str],
    ) -> dict[str, Any] | None:
        """Persist authorized episodic summary, procedure, and repetitive-workflow check."""
        suggestion_dict: dict[str, Any] | None = None
        if self.workflow_learner is not None and plan.status == "completed":
            try:
                suggestion = await asyncio.to_thread(self.workflow_learner.observe_completed_plan, plan)
                if suggestion is not None:
                    suggestion_dict = suggestion.to_dict()
            except Exception:
                pass
        if self.memory_manager is None:
            return suggestion_dict
        try:
            ep_type = "completed_task" if plan.status == "completed" else (
                "recoverable_error" if plan.status == "failed" else "execution_outcome"
            )
            unfinished = [
                s.description for s in plan.steps if s.status not in {"completed", "skipped"}
            ]
            errors = [
                f"{s.description}: {s.result_summary}"
                for s in plan.steps
                if s.status == "failed"
            ]
            await self.memory_manager.record_episode_async(
                episode_type=ep_type,  # type: ignore[arg-type]
                title=plan.objective[:120],
                summary=summary,
                objective=plan.objective,
                outcome_status=plan.status,
                errors=errors,
                artifact_paths=artifacts,
                unfinished_steps=unfinished,
                source="orchestrator",
            )

            completed_steps = [
                s for s in plan.steps
                if s.status == "completed" and s.risk_level != "high"
            ]
            if plan.status == "completed" and completed_steps:
                for step in completed_steps:
                    await asyncio.to_thread(self.memory_manager.record_tool_usage, step.tool_name)
                if len(completed_steps) >= 2:
                    await asyncio.to_thread(
                        self.memory_manager.save_procedure,
                        name=f"Procedure: {plan.objective[:80]}",
                        trigger_summary=plan.objective,
                        steps=[s.to_dict() for s in completed_steps],
                        source="verified_execution",
                        verified=True,
                    )
        except Exception:
            pass
        return suggestion_dict
