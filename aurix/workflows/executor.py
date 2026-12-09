"""M7.5 Workflow Execution Engine integrating learned workflows with M5 Planner, Validator & Orchestrator."""

from __future__ import annotations

import os
from pathlib import Path
import re
from typing import Any

from aurix.memory.extractor import contains_secret_pattern
from aurix.memory.models import utc_now_iso
from aurix.orchestrator.engine import OrchestrationEngine, OrchestrationOutcome
from aurix.orchestrator.state import OrchestratorState
from aurix.planner.task_models import ExecutionPlan, PlanStep
from aurix.security import PolicyError, _is_reparse_or_symlink, resolve_authorized_folder
from aurix.workflows.models import WorkflowVersionRecord
from aurix.workflows.store import WorkflowStore


_INPUT_PLACEHOLDER_RE = re.compile(r"\{\{input\.([A-Za-z0-9_.-]+)\}\}")


class WorkflowExecutionEngine:
    """Executes approved workflows safely with parameter substitution, precondition checks, and history logging."""

    def __init__(
        self,
        store: WorkflowStore,
        orchestrator: OrchestrationEngine,
        *,
        workspace_dir: Path,
        allowed_dirs: tuple[Path, ...] = (),
    ) -> None:
        self.store = store
        self.orchestrator = orchestrator
        self.workspace_dir = Path(workspace_dir)
        self.allowed_dirs = tuple(allowed_dirs)

    def _resolve_inputs(
        self,
        workflow: WorkflowVersionRecord,
        provided: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], str | None]:
        values: dict[str, Any] = {}
        for param in workflow.input_parameters:
            if param.default_value is not None:
                values[param.name] = param.default_value

        for k, v in (provided or {}).items():
            if isinstance(v, str) and contains_secret_pattern(v):
                return {}, f"Input parameter '{k}' appears to contain a secret or credential and was rejected."
            values[k] = v

        missing = [
            p.name
            for p in workflow.input_parameters
            if p.required and (p.name not in values or values[p.name] in ("", None))
        ]
        if missing:
            return {}, f"Missing required workflow input parameter(s): {', '.join(missing)}."
        return values, None

    @staticmethod
    def _substitute_args(
        raw_args: dict[str, Any],
        inputs: dict[str, Any],
    ) -> dict[str, Any]:
        resolved: dict[str, Any] = {}
        for k, v in raw_args.items():
            if isinstance(v, str):
                def _sub(match: re.Match[str]) -> str:
                    pname = match.group(1)
                    if pname in inputs and inputs[pname] is not None:
                        return str(inputs[pname])
                    return match.group(0)

                resolved[k] = _INPUT_PLACEHOLDER_RE.sub(_sub, v)
            else:
                resolved[k] = v
        return resolved

    def _validate_preconditions(
        self,
        workflow: WorkflowVersionRecord,
        resolved_steps: list[PlanStep],
    ) -> str | None:
        """Verify workflow preconditions before running any step; never improvise around invalid preconditions."""
        if not workflow.approved:
            return f"Workflow '{workflow.name}' v{workflow.version} is not approved for execution."

        registry = self.orchestrator.registry
        for step in resolved_steps:
            if registry.get(step.tool_name) is None:
                return f"Precondition failed: required tool '{step.tool_name}' is not registered."

            # Validate authorized folder precondition before starting
            if "folder" in step.tool_args and step.tool_args["folder"]:
                folder_arg = str(step.tool_args["folder"])
                try:
                    resolved_dir = resolve_authorized_folder(
                        folder_arg,
                        self.workspace_dir,
                        self.allowed_dirs,
                    )
                except PolicyError as exc:
                    return f"Precondition failed for folder '{folder_arg}': {exc.message}"
                if not resolved_dir.exists() or not resolved_dir.is_dir():
                    return (
                        f"Precondition failed: authorized folder '{folder_arg}' "
                        f"({resolved_dir}) does not exist."
                    )

            # Validate input document/spreadsheet existence when not produced by an earlier step
            if step.tool_name in {"read_document", "analyze_spreadsheet"} and not step.depends_on:
                pq = str(step.tool_args.get("path_or_query", "")).strip()
                folder_arg = str(step.tool_args.get("folder", "documents"))
                if pq and "{{" not in pq:
                    try:
                        folder_root = resolve_authorized_folder(
                            folder_arg,
                            self.workspace_dir,
                            self.allowed_dirs,
                        )
                    except PolicyError as exc:
                        return f"Precondition failed: {exc.message}"
                    cand = Path(pq)
                    if cand.is_absolute():
                        if _is_reparse_or_symlink(cand) or not cand.is_file():
                            return f"Precondition failed: target file '{pq}' does not exist."
                    else:
                        direct = folder_root / pq
                        matched = direct.is_file()
                        if not matched and folder_root.is_dir():
                            needle = pq.lower()
                            for entry in os.scandir(folder_root):
                                if entry.is_file(follow_symlinks=False) and needle in entry.name.lower():
                                    matched = True
                                    break
                        if not matched:
                            return (
                                f"Precondition failed: required file '{pq}' was not found in "
                                f"folder '{folder_root.name}'."
                            )

        return None

    async def execute_workflow(
        self,
        identifier: str,
        *,
        inputs: dict[str, Any] | None = None,
        approved: bool = False,
    ) -> OrchestrationOutcome:
        """Execute an approved reusable workflow through the M5 validator & orchestrator."""
        wf = self.store.get_workflow(identifier)
        if wf is None:
            return OrchestrationOutcome(
                state=OrchestratorState.FAILED,
                message=f"No active saved workflow matching '{identifier}' was found.",
            )

        started_at = utc_now_iso()
        resolved_inputs, input_err = self._resolve_inputs(wf, inputs)
        if input_err:
            self.store.record_run(
                workflow_id=wf.workflow_id,
                version=wf.version,
                inputs=inputs or {},
                status="precondition_failed",
                summary=input_err,
                failure_reason=input_err,
                started_at=started_at,
            )
            return OrchestrationOutcome(state=OrchestratorState.FAILED, message=input_err)

        plan_steps: list[PlanStep] = []
        for spec in wf.steps:
            tool_spec = self.orchestrator.registry.get(spec.tool_name)
            step_args = self._substitute_args(spec.tool_args, resolved_inputs)
            if approved and spec.tool_name in {"organize_folder"}:
                step_args["confirmed"] = True
            plan_steps.append(
                PlanStep(
                    step_id=spec.step_id,
                    description=spec.description,
                    tool_name=spec.tool_name,
                    tool_args=step_args,
                    depends_on=list(spec.depends_on),
                    preconditions=list(spec.preconditions),
                    expected_outcome=spec.expected_outcome,
                    risk_level=tool_spec.risk_level if tool_spec else "medium",
                    requires_approval=spec.requires_approval and not approved,
                    approved=bool(approved),
                    timeout_seconds=tool_spec.timeout_seconds if (tool_spec and tool_spec.timeout_seconds) else 25.0,
                    spoken_progress=f"Running workflow step: {spec.description}",
                )
            )

        pre_err = self._validate_preconditions(wf, plan_steps)
        if pre_err:
            self.store.record_run(
                workflow_id=wf.workflow_id,
                version=wf.version,
                inputs=resolved_inputs,
                status="precondition_failed",
                summary=pre_err,
                failure_reason=pre_err,
                started_at=started_at,
            )
            return OrchestrationOutcome(state=OrchestratorState.FAILED, message=pre_err)

        plan = ExecutionPlan(
            plan_id=f"wfrun-{wf.workflow_id[:12]}-v{wf.version}",
            objective=f"Execute workflow '{wf.name}' (v{wf.version})",
            intent_category="workflow_execution",
            steps=plan_steps,
            status="draft",
        )
        report = self.orchestrator.validator.validate(plan)
        if not report.valid:
            err_msg = "Workflow validation failed: " + "; ".join(report.errors)
            self.store.record_run(
                workflow_id=wf.workflow_id,
                version=wf.version,
                inputs=resolved_inputs,
                status="failed",
                summary=err_msg,
                failure_reason=err_msg,
                started_at=started_at,
            )
            return OrchestrationOutcome(state=OrchestratorState.FAILED, message=err_msg, plan=plan)

        # Reset stop/pause flags and execute through M5 orchestrator loop cleanly
        self.orchestrator._pause_event.clear()
        self.orchestrator._cancel_event.clear()
        self.orchestrator.controller.clear_stop()
        self.orchestrator._tried_signatures.clear()
        self.orchestrator.context.set_plan(plan)

        outcome = await self.orchestrator._execute_plan_loop(plan)
        run_status = outcome.state.value.lower()
        failure_reason = outcome.message if outcome.state == OrchestratorState.FAILED else None
        self.store.record_run(
            workflow_id=wf.workflow_id,
            version=wf.version,
            inputs=resolved_inputs,
            status=run_status,
            summary=outcome.message,
            failure_reason=failure_reason,
            started_at=started_at,
        )
        return outcome

    def explain_last_failure(self, identifier: str) -> str:
        """Answer 'Why did the workflow fail?' accurately from stored run diagnostics."""
        wf = self.store.get_workflow(identifier)
        if wf is None:
            return f"No saved workflow named '{identifier}' was found."
        runs = self.store.get_runs(wf.workflow_id, limit=5)
        failed = next((r for r in runs if r["status"] in {"failed", "precondition_failed"}), None)
        if failed is None:
            if wf.last_error:
                return f"Workflow '{wf.name}' last error: {wf.last_error}"
            return f"Workflow '{wf.name}' (v{wf.version}) has no recorded execution failures."
        return (
            f"Workflow '{wf.name}' (v{failed['version']}) failed on {failed['finished_at'][:19]} "
            f"({failed['status']}): {failed['failure_reason'] or failed['summary']}"
        )
