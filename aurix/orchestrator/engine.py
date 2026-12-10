"""Main M5 autonomous Observe-Plan-Validate-Act-Verify-Replan orchestration engine."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import time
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
from aurix.recovery import (
    CheckpointManager,
    FailureDetector,
    RecoveryMemoryStore,
    RecoveryPlanner,
    RootCauseAnalyzer,
    SystemHealthMonitor,
)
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
    root_cause: dict[str, Any] | None = None
    health_snapshot: dict[str, Any] | None = None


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
        failure_detector: FailureDetector | None = None,
        root_cause_analyzer: RootCauseAnalyzer | None = None,
        recovery_planner: RecoveryPlanner | None = None,
        checkpoint_manager: CheckpointManager | None = None,
        health_monitor: SystemHealthMonitor | None = None,
        recovery_memory: RecoveryMemoryStore | None = None,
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
        self.failure_detector = failure_detector or FailureDetector()
        self.root_cause_analyzer = root_cause_analyzer or RootCauseAnalyzer()
        self.recovery_memory = recovery_memory
        self.recovery_planner = recovery_planner or RecoveryPlanner(
            registry,
            self.validator,
            base_replanner=self.replanner,
            recovery_memory=recovery_memory,
        )
        self.checkpoint_manager = checkpoint_manager
        self.health_monitor = health_monitor
        self.executor = StepExecutor(controller)
        self.verifier = StepVerifier()
        self._on_progress = on_progress

        self.state: OrchestratorState = OrchestratorState.IDLE
        self._pause_event = asyncio.Event()
        self._cancel_event = asyncio.Event()
        self._tried_signatures: set[tuple[str, str]] = set()
        self._step_recovery_retries: dict[str, int] = {}
        self._pending_recovery_meta: dict[str, dict[str, Any]] = {}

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
        self._step_recovery_retries.clear()
        self._pending_recovery_meta.clear()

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

            if self.checkpoint_manager is not None:
                backup_paths = self._collect_backup_paths(step)
                self.checkpoint_manager.create_checkpoint(
                    plan,
                    self.context,
                    step_id=step.step_id,
                    paths_to_backup=backup_paths,
                )

            sig = (step.tool_name, json.dumps(step.tool_args, sort_keys=True, default=str))
            self._tried_signatures.add(sig)

            t_step_start = time.monotonic()
            result = await self.executor.execute_step(
                plan.plan_id,
                step,
                self.context,
                cancel_event=self._cancel_event,
            )
            step_elapsed = time.monotonic() - t_step_start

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

            if self.checkpoint_manager is not None and step.tool_name in {
                "create_note",
                "create_document",
                "create_presentation",
                "capture_screenshot",
                "analyze_spreadsheet",
            }:
                for art in result.artifact_paths:
                    self.checkpoint_manager.record_created_artifact(plan.plan_id, art)

            verification = self.verifier.verify(step, result)
            step.result_summary = verification.summary
            step.result_evidence = dict(result.evidence)
            step.artifact_paths = list(result.artifact_paths)
            step.error_code = result.error_code
            self.context.record_step_result(step.step_id, result)

            if verification.passed:
                step.status = "completed"
                pending_rec = self._pending_recovery_meta.pop(step.step_id, None)
                if pending_rec is not None and self.recovery_memory is not None:
                    await asyncio.to_thread(
                        self.recovery_memory.record_attempt,
                        plan_id=plan.plan_id,
                        step_id=step.step_id,
                        tool_name=pending_rec["orig_tool"],
                        error_code=pending_rec["error_code"],
                        category=pending_rec["category"],
                        root_cause=pending_rec["root_cause"],
                        recovery_strategy=pending_rec["strategy"],
                        recovery_tool=step.tool_name,
                        success=True,
                        duration_ms=round(step_elapsed * 1000.0, 2),
                    )
                continue

            # M9: Failure Detection -> Health Check -> Root Cause Analysis -> Recovery Planning
            step.status = "failed"
            pending_rec = self._pending_recovery_meta.pop(step.step_id, None)
            if pending_rec is not None and self.recovery_memory is not None:
                await asyncio.to_thread(
                    self.recovery_memory.record_attempt,
                    plan_id=plan.plan_id,
                    step_id=step.step_id,
                    tool_name=pending_rec["orig_tool"],
                    error_code=pending_rec["error_code"],
                    category=pending_rec["category"],
                    root_cause=pending_rec["root_cause"],
                    recovery_strategy=pending_rec["strategy"],
                    recovery_tool=step.tool_name,
                    success=False,
                    duration_ms=round(step_elapsed * 1000.0, 2),
                )

            signal = self.failure_detector.detect(
                step,
                result,
                verification=verification,
                elapsed_seconds=step_elapsed,
            )
            health_snap = (
                await asyncio.to_thread(self.health_monitor.check)
                if self.health_monitor is not None
                else None
            )
            assert signal is not None
            rca = self.root_cause_analyzer.analyze(
                signal,
                health=health_snap,
                context=self.context,
                prior_attempts=self._step_recovery_retries.get(step.step_id, 0),
            )
            rec_plan = self.recovery_planner.plan_recovery(
                plan,
                step,
                signal,
                rca,
                result,
                tried_signatures=self._tried_signatures,
                prior_retries_for_step=self._step_recovery_retries.get(step.step_id, 0),
            )

            self._emit(
                OrchestratorState.REPLANNING,
                f"Recovery ({rec_plan.strategy}): {rec_plan.reason}",
                plan_id=plan.plan_id,
                step_id=step.step_id,
            )

            if rec_plan.strategy == "RETRY_WITH_BACKOFF":
                self._step_recovery_retries[step.step_id] = (
                    self._step_recovery_retries.get(step.step_id, 0) + 1
                )
                plan.replan_count += 1
                if rec_plan.backoff_seconds > 0:
                    await asyncio.sleep(rec_plan.backoff_seconds)
                if self._cancel_event.is_set():
                    step.status = "cancelled"
                    plan.status = "cancelled"
                    return OrchestrationOutcome(state=OrchestratorState.CANCELLED, message="Task cancelled.", plan=plan)
                step.status = "pending"
                continue

            if rec_plan.alternative_steps:
                alt = rec_plan.alternative_steps[0]
                plan.replan_count += 1
                step.status = "replanned"
                idx = plan.steps.index(step)
                for later in plan.steps[idx + 1 :]:
                    if step.step_id in later.depends_on:
                        later.depends_on = [alt.step_id if d == step.step_id else d for d in later.depends_on]
                plan.steps.insert(idx + 1, alt)
                self._pending_recovery_meta[alt.step_id] = {
                    "orig_tool": step.tool_name,
                    "error_code": signal.error_code,
                    "category": signal.category.value,
                    "root_cause": rca.root_cause,
                    "strategy": rec_plan.strategy,
                }
                continue

            if self.recovery_memory is not None:
                await asyncio.to_thread(
                    self.recovery_memory.record_attempt,
                    plan_id=plan.plan_id,
                    step_id=step.step_id,
                    tool_name=step.tool_name,
                    error_code=signal.error_code,
                    category=signal.category.value,
                    root_cause=rca.root_cause,
                    recovery_strategy=rec_plan.strategy,
                    recovery_tool="",
                    success=False,
                    duration_ms=round(step_elapsed * 1000.0, 2),
                )

            rollback_note = ""
            if rec_plan.should_rollback_checkpoint and self.checkpoint_manager is not None:
                cp = self.checkpoint_manager.get_latest_checkpoint(plan.plan_id)
                if cp is not None:
                    rb = self.checkpoint_manager.rollback(cp.checkpoint_id, plan, self.context, restore_files=True)
                    if rb.get("ok"):
                        rollback_note = f" {rb['message']}"

            plan.status = "failed"
            msg = f"Task stopped at '{step.description}': {verification.summary} (Root cause: {rca.root_cause}){rollback_note}"
            self._emit(OrchestratorState.FAILED, msg, plan_id=plan.plan_id, step_id=step.step_id)
            await self._record_plan_outcome(plan, msg, [])
            return OrchestrationOutcome(
                state=OrchestratorState.FAILED,
                message=msg,
                plan=plan,
                root_cause=rca.to_dict(),
                health_snapshot=health_snap.to_dict() if health_snap else None,
            )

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

    @staticmethod
    def _collect_backup_paths(step: PlanStep) -> list[str]:
        """Identify existing local file arguments worth checkpointing before modifying operations."""
        paths: list[str] = []
        if step.tool_name == "organize_folder":
            folder_val = str(step.tool_args.get("folder", "")).strip()
            p = Path(folder_val)
            if p.is_dir():
                try:
                    with os.scandir(p) as it:
                        for entry in it:
                            if entry.is_file(follow_symlinks=False):
                                paths.append(entry.path)
                                if len(paths) >= 25:
                                    break
                except OSError:
                    pass
        else:
            for key in ("path_or_query", "file"):
                val = step.tool_args.get(key)
                if isinstance(val, str) and os.path.isabs(val) and os.path.isfile(val):
                    paths.append(val)
        return paths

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
