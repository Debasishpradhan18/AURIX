"""M7 voice-accessible workflow observation, management, execution, optimization & versioning tools."""

from __future__ import annotations

import asyncio
import json
from typing import Any

from aurix.actions import ActionResult
from aurix.memory.manager import MemoryManager
from aurix.orchestrator.state import OrchestratorState
from aurix.workflows.executor import WorkflowExecutionEngine
from aurix.workflows.extractor import WorkflowExtractor
from aurix.workflows.learner import WorkflowLearner
from aurix.workflows.observer import WorkflowObservationEngine
from aurix.workflows.store import WorkflowStore


class WorkflowToolController:
    """Async non-blocking handlers exposing AURIX M7 self-learning workflow engine to Gemini Live."""

    def __init__(
        self,
        *,
        observer: WorkflowObservationEngine,
        extractor: WorkflowExtractor,
        store: WorkflowStore,
        learner: WorkflowLearner,
        executor: WorkflowExecutionEngine,
        memory_manager: MemoryManager | None = None,
    ) -> None:
        self.observer = observer
        self.extractor = extractor
        self.store = store
        self.learner = learner
        self.executor = executor
        self.memory_manager = memory_manager

    async def start_workflow_observation(
        self,
        workflow_name: str,
        allowed_apps: str = "",
        confirmed: bool = False,
        *,
        action_id: str,
    ) -> ActionResult:
        apps = tuple(a.strip() for a in allowed_apps.split(",") if a.strip())
        res = await asyncio.to_thread(
            self.observer.start_observation,
            workflow_name,
            confirmed=bool(confirmed),
            allowed_apps=apps,
        )
        if res.get("approval_required"):
            return ActionResult(
                action_id=action_id,
                tool_name="start_workflow_observation",
                status="approval_required",
                ok=False,
                message=str(res.get("message")),
                evidence=res,
                error_code=res.get("error_code"),
            )
        ok = bool(res.get("ok"))
        return ActionResult(
            action_id=action_id,
            tool_name="start_workflow_observation",
            status="verified" if ok else "failed",
            ok=ok,
            message=str(res.get("message", "")),
            evidence=res,
            error_code=res.get("error_code"),
        )

    async def control_workflow_observation(
        self,
        action: str,
        save_name: str = "",
        description: str = "",
        *,
        action_id: str,
    ) -> ActionResult:
        act = (action or "").strip().lower()
        if act == "pause":
            res = await asyncio.to_thread(self.observer.pause_observation)
        elif act == "resume":
            res = await asyncio.to_thread(self.observer.resume_observation)
        elif act == "stop":
            res = await asyncio.to_thread(self.observer.stop_observation)
        elif act == "status":
            res = await asyncio.to_thread(self.observer.get_status)
            sess = res.get("session")
            msg = (
                f"Observation state: {res['state']}. "
                + (
                    f"Session '{sess['label']}' has {sess['action_count']} recognized action(s)."
                    if sess
                    else "No observation session recorded."
                )
            )
            return ActionResult(
                action_id=action_id,
                tool_name="control_workflow_observation",
                status="verified",
                ok=True,
                message=msg,
                evidence=res,
            )
        elif act == "save":
            if self.observer.is_observing or self.observer.state == "paused":
                await asyncio.to_thread(self.observer.stop_observation)
            session = self.observer.last_completed_session
            if session is None:
                return ActionResult(
                    action_id=action_id,
                    tool_name="control_workflow_observation",
                    status="failed",
                    ok=False,
                    message="No observed workflow session is available to save.",
                    error_code="NO_OBSERVATION_SESSION",
                )
            prefs = (
                await asyncio.to_thread(self.memory_manager.get_user_preferences)
                if self.memory_manager is not None
                else None
            )
            wf, warnings = await asyncio.to_thread(
                self.extractor.extract_workflow,
                session,
                name=save_name.strip() or session.label,
                description=description.strip() or None,
                user_preferences=prefs,
            )
            if wf is None:
                return ActionResult(
                    action_id=action_id,
                    tool_name="control_workflow_observation",
                    status="failed",
                    ok=False,
                    message="Could not extract a reusable workflow: " + " ".join(warnings),
                    evidence={"warnings": warnings, "session": session.to_dict()},
                    error_code="WORKFLOW_EXTRACTION_EMPTY",
                )
            saved = await asyncio.to_thread(self.store.save_workflow, wf)
            if self.memory_manager is not None:
                await asyncio.to_thread(
                    self.memory_manager.save_procedure,
                    name=saved.name,
                    trigger_summary=saved.description,
                    steps=[s.to_dict() for s in saved.steps],
                    source="learned_workflow",
                    verified=True,
                )
            return ActionResult(
                action_id=action_id,
                tool_name="control_workflow_observation",
                status="verified",
                ok=True,
                message=(
                    f"Saved workflow '{saved.name}' ({saved.workflow_id}, v{saved.version}) "
                    f"with {len(saved.steps)} verified step(s)."
                ),
                evidence={"workflow": saved.to_dict(), "warnings": warnings},
            )
        else:
            return ActionResult(
                action_id=action_id,
                tool_name="control_workflow_observation",
                status="failed",
                ok=False,
                message=f"Unsupported observation control action '{action}'.",
                error_code="INVALID_ARGUMENT",
            )

        ok = bool(res.get("ok"))
        return ActionResult(
            action_id=action_id,
            tool_name="control_workflow_observation",
            status="verified" if ok else "failed",
            ok=ok,
            message=str(res.get("message", "")),
            evidence=res,
            error_code=res.get("error_code"),
        )

    async def manage_workflows(
        self,
        action: str,
        workflow: str = "",
        version: int = 0,
        confirmed: bool = False,
        *,
        action_id: str,
    ) -> ActionResult:
        act = (action or "").strip().lower()
        if act == "list":
            items = await asyncio.to_thread(self.store.list_workflows)
            serialized = [w.to_dict() for w in items]
            if not serialized:
                return ActionResult(
                    action_id=action_id,
                    tool_name="manage_workflows",
                    status="verified",
                    ok=True,
                    message="No saved workflows are stored yet.",
                    evidence={"count": 0, "workflows": []},
                )
            lines = [
                f"- [{w['workflow_id']}] {w['name']} (v{w['version']}, {len(w['steps'])} step(s))"
                for w in serialized[:15]
            ]
            return ActionResult(
                action_id=action_id,
                tool_name="manage_workflows",
                status="verified",
                ok=True,
                message=f"Found {len(serialized)} saved workflow(s):\n" + "\n".join(lines),
                evidence={"count": len(serialized), "workflows": serialized},
            )

        if act == "inspect":
            ver = int(version) if version and int(version) > 0 else None
            wf = await asyncio.to_thread(self.store.get_workflow, workflow, version=ver)
            if wf is None:
                return ActionResult(
                    action_id=action_id,
                    tool_name="manage_workflows",
                    status="failed",
                    ok=False,
                    message=f"No saved workflow matching '{workflow}' was found.",
                    error_code="WORKFLOW_NOT_FOUND",
                )
            versions = await asyncio.to_thread(self.store.list_versions, wf.workflow_id)
            return ActionResult(
                action_id=action_id,
                tool_name="manage_workflows",
                status="verified",
                ok=True,
                message=(
                    f"Workflow '{wf.name}' ({wf.workflow_id}, active v{wf.version}, "
                    f"{len(versions)} total version(s)): "
                    + "; ".join(f"{s.step_id}: {s.description}" for s in wf.steps)
                ),
                evidence={"workflow": wf.to_dict(), "versions": [v.version for v in versions]},
            )

        if act == "delete":
            res = await asyncio.to_thread(self.store.delete_workflow, workflow)
            ok = bool(res.get("ok"))
            return ActionResult(
                action_id=action_id,
                tool_name="manage_workflows",
                status="verified" if ok else "failed",
                ok=ok,
                message=str(res.get("message", "")),
                evidence=res,
                error_code=res.get("error_code"),
            )

        if act == "history":
            wf = await asyncio.to_thread(self.store.get_workflow, workflow)
            if wf is None:
                return ActionResult(
                    action_id=action_id,
                    tool_name="manage_workflows",
                    status="failed",
                    ok=False,
                    message=f"No saved workflow matching '{workflow}' was found.",
                    error_code="WORKFLOW_NOT_FOUND",
                )
            runs = await asyncio.to_thread(self.store.get_runs, wf.workflow_id)
            return ActionResult(
                action_id=action_id,
                tool_name="manage_workflows",
                status="verified",
                ok=True,
                message=f"Workflow '{wf.name}' has {len(runs)} recent run(s) (successes={wf.success_count}, failures={wf.failure_count}).",
                evidence={"workflow_id": wf.workflow_id, "runs": runs},
            )

        if act == "why_failed":
            explanation = await asyncio.to_thread(self.executor.explain_last_failure, workflow)
            return ActionResult(
                action_id=action_id,
                tool_name="manage_workflows",
                status="verified",
                ok=True,
                message=explanation,
                evidence={"workflow": workflow, "explanation": explanation},
            )

        if act == "suggest":
            cands = await asyncio.to_thread(self.store.list_automation_candidates, min_occurrences=self.learner.min_repetitions)
            if not cands:
                return ActionResult(
                    action_id=action_id,
                    tool_name="manage_workflows",
                    status="verified",
                    ok=True,
                    message="No repeated tasks have reached the automation suggestion threshold yet.",
                    evidence={"count": 0, "candidates": []},
                )
            first = cands[0]
            prompt = (
                f"I noticed that you repeatedly perform '{first['title']}' ({first['occurrence_count']} times). "
                "Would you like me to create a reusable workflow?"
            )
            return ActionResult(
                action_id=action_id,
                tool_name="manage_workflows",
                status="verified",
                ok=True,
                message=prompt,
                evidence={"count": len(cands), "top_candidate": {"signature": first["signature"], "title": first["title"], "occurrence_count": first["occurrence_count"]}},
            )

        if act == "create_from_suggestion":
            res = await asyncio.to_thread(
                self.learner.create_workflow_from_suggestion,
                name=workflow.strip() or None,
                confirmed=bool(confirmed),
            )
            if res.get("approval_required"):
                return ActionResult(
                    action_id=action_id,
                    tool_name="manage_workflows",
                    status="approval_required",
                    ok=False,
                    message=str(res.get("message")),
                    evidence=res,
                    error_code=res.get("error_code"),
                )
            ok = bool(res.get("ok"))
            return ActionResult(
                action_id=action_id,
                tool_name="manage_workflows",
                status="verified" if ok else "failed",
                ok=ok,
                message=str(res.get("message", "")),
                evidence=res,
                error_code=res.get("error_code"),
            )

        return ActionResult(
            action_id=action_id,
            tool_name="manage_workflows",
            status="failed",
            ok=False,
            message=f"Unsupported workflow action '{action}'.",
            error_code="INVALID_ARGUMENT",
        )

    async def run_workflow(
        self,
        workflow: str,
        inputs_json: str = "{}",
        approved: bool = False,
        *,
        action_id: str,
    ) -> ActionResult:
        parsed_inputs: dict[str, Any] = {}
        raw = (inputs_json or "").strip()
        if raw:
            try:
                loaded = json.loads(raw)
                if not isinstance(loaded, dict):
                    raise ValueError("inputs_json must decode to a JSON object.")
                parsed_inputs = loaded
            except Exception as exc:
                return ActionResult(
                    action_id=action_id,
                    tool_name="run_workflow",
                    status="failed",
                    ok=False,
                    message=f"Invalid inputs_json: {exc}",
                    error_code="INVALID_ARGUMENT",
                )

        outcome = await self.executor.execute_workflow(
            workflow,
            inputs=parsed_inputs,
            approved=bool(approved),
        )
        status_map = {
            OrchestratorState.COMPLETED: "verified",
            OrchestratorState.AWAITING_APPROVAL: "approval_required",
            OrchestratorState.CANCELLED: "cancelled",
            OrchestratorState.PAUSED: "unverified",
            OrchestratorState.FAILED: "failed",
        }
        return ActionResult(
            action_id=action_id,
            tool_name="run_workflow",
            status=status_map.get(outcome.state, "failed"),  # type: ignore[arg-type]
            ok=(outcome.state in {OrchestratorState.COMPLETED, OrchestratorState.PAUSED}),
            message=outcome.message,
            evidence={
                "orchestrator_state": outcome.state.value,
                "plan": outcome.plan.to_dict() if outcome.plan else None,
            },
            artifact_paths=list(outcome.artifact_paths),
        )

    async def improve_workflow(
        self,
        action: str,
        workflow: str,
        feedback: str = "",
        target_version: int = 0,
        confirmed: bool = False,
        *,
        action_id: str,
    ) -> ActionResult:
        act = (action or "").strip().lower()
        wf = await asyncio.to_thread(self.store.get_workflow, workflow)
        if wf is None:
            return ActionResult(
                action_id=action_id,
                tool_name="improve_workflow",
                status="failed",
                ok=False,
                message=f"No saved workflow matching '{workflow}' was found.",
                error_code="WORKFLOW_NOT_FOUND",
            )

        if act == "propose_fix":
            if not feedback.strip():
                return ActionResult(
                    action_id=action_id,
                    tool_name="improve_workflow",
                    status="failed",
                    ok=False,
                    message="Provide feedback describing the requested workflow improvement.",
                    error_code="INVALID_ARGUMENT",
                )
            proposed, diff = await asyncio.to_thread(self.learner.propose_improvement, wf, feedback)
            return ActionResult(
                action_id=action_id,
                tool_name="improve_workflow",
                status="approval_required",
                ok=True,
                message=(
                    f"Prepared draft v{proposed.version} for '{wf.name}' while keeping v{wf.version} active. "
                    f"{diff.summary} Ask to approve v{proposed.version} to activate it."
                ),
                evidence={"draft_version": proposed.to_dict(), "diff": diff.to_dict()},
            )

        if act == "optimize":
            opt = await asyncio.to_thread(self.extractor.optimize_workflow, wf)
            if opt is None:
                return ActionResult(
                    action_id=action_id,
                    tool_name="improve_workflow",
                    status="verified",
                    ok=True,
                    message=f"Workflow '{wf.name}' (v{wf.version}) has no redundant steps to optimize.",
                    evidence={"workflow_id": wf.workflow_id, "version": wf.version},
                )
            proposed, diff = opt
            await asyncio.to_thread(self.store.save_workflow, proposed)
            return ActionResult(
                action_id=action_id,
                tool_name="improve_workflow",
                status="approval_required",
                ok=True,
                message=(
                    f"Proposed optimized draft v{proposed.version} for '{wf.name}'. "
                    f"{diff.summary} Approve v{proposed.version} before replacing v{wf.version}."
                ),
                evidence={"draft_version": proposed.to_dict(), "diff": diff.to_dict()},
            )

        if act == "compare":
            to_v = int(target_version) if target_version and int(target_version) > 0 else None
            diff = await asyncio.to_thread(self.store.compare_versions, wf.workflow_id, to_version=to_v)
            return ActionResult(
                action_id=action_id,
                tool_name="improve_workflow",
                status="verified",
                ok=True,
                message=diff.summary if diff else "Unable to compare versions.",
                evidence=diff.to_dict() if diff else {},
            )

        if act == "approve":
            if not confirmed:
                return ActionResult(
                    action_id=action_id,
                    tool_name="improve_workflow",
                    status="approval_required",
                    ok=False,
                    message=f"Confirm with confirmed=true to activate updated version of '{wf.name}'.",
                    error_code="CONFIRMATION_REQUIRED",
                )
            versions = await asyncio.to_thread(self.store.list_versions, wf.workflow_id)
            ver_num = int(target_version) if target_version and int(target_version) > 0 else versions[-1].version
            activated = await asyncio.to_thread(self.store.approve_and_activate_version, wf.workflow_id, ver_num)
            if activated is None:
                return ActionResult(
                    action_id=action_id,
                    tool_name="improve_workflow",
                    status="failed",
                    ok=False,
                    message=f"Version v{ver_num} not found for '{wf.name}'.",
                    error_code="VERSION_NOT_FOUND",
                )
            return ActionResult(
                action_id=action_id,
                tool_name="improve_workflow",
                status="verified",
                ok=True,
                message=f"Approved and activated workflow '{activated.name}' v{activated.version} (prior version preserved for rollback).",
                evidence={"workflow": activated.to_dict()},
            )

        if act == "rollback":
            ver = int(target_version) if target_version and int(target_version) > 0 else None
            restored = await asyncio.to_thread(self.store.restore_version, wf.workflow_id, ver)
            if restored is None:
                return ActionResult(
                    action_id=action_id,
                    tool_name="improve_workflow",
                    status="failed",
                    ok=False,
                    message=f"Could not find previous version to restore for '{wf.name}'.",
                    error_code="VERSION_NOT_FOUND",
                )
            return ActionResult(
                action_id=action_id,
                tool_name="improve_workflow",
                status="verified",
                ok=True,
                message=f"Rolled back workflow '{restored.name}' to v{restored.version}.",
                evidence={"workflow": restored.to_dict()},
            )

        return ActionResult(
            action_id=action_id,
            tool_name="improve_workflow",
            status="failed",
            ok=False,
            message=f"Unsupported improve_workflow action '{action}'.",
            error_code="INVALID_ARGUMENT",
        )
