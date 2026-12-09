"""M7.5 Repetitive Pattern Learning & M7.6 Adaptive Workflow Improvement."""

from __future__ import annotations

import copy
import json
import re
from typing import Any
import uuid

from aurix.memory.extractor import contains_secret_pattern
from aurix.memory.models import utc_now_iso
from aurix.planner.task_models import ExecutionPlan
from aurix.security import redact_secrets
from aurix.tools.registry import ToolRegistry
from aurix.workflows.extractor import compute_workflow_diff
from aurix.workflows.models import (
    AutomationSuggestion,
    WorkflowDiff,
    WorkflowParameter,
    WorkflowStepSpec,
    WorkflowVersionRecord,
)
from aurix.workflows.store import WorkflowStore


_TRIVIAL_TOOLS: frozenset[str] = frozenset(
    {
        "get_local_time",
        "get_system_info",
        "list_installed_apps",
        "recall_information",
        "search_memory",
        "list_memories",
        "get_task_history",
        "retrieve_user_preferences",
    }
)


class WorkflowLearner:
    """Detects repetitive authorized tasks and generates approval-gated workflow improvements."""

    def __init__(
        self,
        store: WorkflowStore,
        *,
        registry: ToolRegistry | None = None,
        min_repetitions: int = 2,
        secrets_to_redact: tuple[str, ...] = (),
    ) -> None:
        self.store = store
        self.registry = registry
        self.min_repetitions = max(2, int(min_repetitions))
        self.secrets_to_redact = secrets_to_redact

    # ------------------------------------------------------------------
    # Stage 5: Repetitive Task Detection (Suggest, Never Auto-Activate)
    # ------------------------------------------------------------------

    def observe_completed_execution(
        self,
        *,
        title: str,
        steps: list[dict[str, Any]],
    ) -> AutomationSuggestion | None:
        """Record a completed tool sequence and suggest automation if repeated."""
        valid_specs: list[WorkflowStepSpec] = []
        sig_parts: list[str] = []

        for idx, raw in enumerate(steps, start=1):
            tool_name = str(raw.get("tool_name", "")).strip()
            if not tool_name or tool_name in _TRIVIAL_TOOLS:
                continue
            if self.registry is not None and self.registry.get(tool_name) is None:
                continue
            args = dict(raw.get("tool_args") or {})
            args.pop("confirmed", None)
            serialized = json.dumps(args, sort_keys=True, default=str)
            if contains_secret_pattern(serialized):
                return None

            sig_parts.append(f"{tool_name}:{','.join(sorted(args.keys()))}")
            valid_specs.append(
                WorkflowStepSpec(
                    step_id=f"s{idx}",
                    description=redact_secrets(
                        str(raw.get("description") or f"Execute {tool_name}"),
                        self.secrets_to_redact,
                    ),
                    tool_name=tool_name,
                    tool_args=args,
                    depends_on=[f"s{idx - 1}"] if idx > 1 else [],
                    expected_outcome=str(raw.get("expected_outcome") or f"{tool_name} completes"),
                )
            )

        if not valid_specs:
            return None

        # Normalize signature cleanly so repeating the same workflow type triggers detection
        clean_title = redact_secrets(" ".join(title.split()), self.secrets_to_redact)[:80]
        signature = "|".join(sig_parts)

        # Skip suggesting if an active workflow with exact same required tool chain & name already exists
        for existing in self.store.list_workflows(limit=50):
            if existing.required_tools == [s.tool_name for s in valid_specs] and (
                existing.name.lower() == clean_title.lower()
            ):
                return None

        count = self.store.record_pattern_occurrence(
            signature=signature,
            title=clean_title,
            steps=valid_specs,
        )
        if count < self.min_repetitions:
            return None

        return AutomationSuggestion(
            pattern_signature=signature,
            title=clean_title,
            occurrence_count=count,
            sample_tools=[s.tool_name for s in valid_specs],
            suggested_prompt=(
                f"I noticed that you repeatedly perform '{clean_title}'. "
                "Would you like me to create a reusable workflow?"
            ),
            steps=valid_specs,
        )

    def observe_completed_plan(self, plan: ExecutionPlan) -> AutomationSuggestion | None:
        if plan.status != "completed":
            return None
        completed = [s.to_dict() for s in plan.steps if s.status == "completed" and s.risk_level != "high"]
        if not completed:
            return None
        return self.observe_completed_execution(title=plan.objective, steps=completed)

    def create_workflow_from_suggestion(
        self,
        *,
        pattern_signature: str | None = None,
        name: str | None = None,
        confirmed: bool = False,
    ) -> dict[str, Any]:
        """Convert a repeated pattern into an active workflow ONLY after explicit user approval."""
        if not confirmed:
            return {
                "ok": False,
                "approval_required": True,
                "error_code": "WORKFLOW_CREATION_CONFIRMATION_REQUIRED",
                "message": "Confirm before saving the suggested automation as an active workflow.",
            }

        candidates = self.store.list_automation_candidates(min_occurrences=self.min_repetitions)
        target = None
        if pattern_signature:
            target = next((c for c in candidates if c["signature"] == pattern_signature), None)
        elif candidates:
            target = candidates[0]

        if target is None:
            return {
                "ok": False,
                "error_code": "NO_SUGGESTION_FOUND",
                "message": "No pending repeated-task workflow suggestion was found.",
            }

        steps: list[WorkflowStepSpec] = target["steps"]
        now_iso = utc_now_iso()
        wf_name = (name or target["title"] or "Automated Workflow")[:100]
        params: list[WorkflowParameter] = []
        seen_params: set[str] = set()
        for step in steps:
            for k in ("folder", "query", "title", "path_or_query"):
                if k in step.tool_args and k not in seen_params:
                    seen_params.add(k)
                    param_name = "file" if k == "path_or_query" else k
                    params.append(
                        WorkflowParameter(
                            name=param_name,
                            description=f"Reusable parameter '{param_name}'",
                            default_value=step.tool_args[k],
                        )
                    )
                    step.tool_args[k] = f"{{{{input.{param_name}}}}}"

        wf = WorkflowVersionRecord(
            workflow_id=f"wf-{uuid.uuid4().hex[:10]}",
            version=1,
            name=wf_name,
            description=f"Reusable workflow created from repeated pattern '{target['title']}'.",
            created_at=now_iso,
            updated_at=now_iso,
            required_tools=list(dict.fromkeys(s.tool_name for s in steps)),
            input_parameters=params,
            steps=steps,
            preconditions=["Required tools and authorized folders remain available"],
            expected_outcomes=[s.expected_outcome for s in steps],
            trigger_phrases=[wf_name.lower()],
            approved=True,
            is_active=True,
            source="repeated_pattern_approved",
            change_note="Created from user-approved repetition suggestion",
        )
        self.store.save_workflow(wf)
        self.store.mark_pattern_promoted(target["signature"], wf.workflow_id)
        return {
            "ok": True,
            "workflow": wf.to_dict(),
            "message": f"Created reusable workflow '{wf.name}' ({wf.workflow_id}, v1).",
        }

    # ------------------------------------------------------------------
    # Stage 7: Adaptive Workflow Improvement (Diff + Approval Required)
    # ------------------------------------------------------------------

    def propose_improvement(
        self,
        workflow: WorkflowVersionRecord,
        feedback: str,
    ) -> tuple[WorkflowVersionRecord, WorkflowDiff]:
        """Generate a proposed new workflow version from user feedback without modifying active v."""
        clean_fb = redact_secrets(" ".join(feedback.strip().split()), self.secrets_to_redact)
        lower_fb = clean_fb.lower()

        new_steps = copy.deepcopy(workflow.steps)
        new_params = copy.deepcopy(workflow.input_parameters)
        modified_any = False

        # 1. Chart preference adjustments (e.g., "use a line chart", "use pie chart")
        chart_match = re.search(r"\b(bar|line|pie)\s*(?:chart|graph|plot)?\b", lower_fb)
        if chart_match:
            desired_chart = chart_match.group(1)
            for step in new_steps:
                if step.tool_name == "analyze_spreadsheet":
                    step.tool_args["generate_chart"] = True
                    step.tool_args["chart_type"] = desired_chart
                    step.description = re.sub(
                        r"\s*\(chart:.*?\)$",
                        "",
                        step.description,
                    ) + f" (chart: {desired_chart})"
                    step.expected_outcome = f"Spreadsheet analyzed with verified {desired_chart} chart."
                    modified_any = True

        # 2. Output document format adjustment (e.g., "use docx", "use markdown", "use txt")
        fmt_match = re.search(r"\b(docx|word|markdown|md|txt|text)\b", lower_fb)
        if fmt_match:
            fmt_raw = fmt_match.group(1)
            target_fmt = {"word": "docx", "markdown": "md", "text": "txt"}.get(fmt_raw, fmt_raw)
            for step in new_steps:
                if step.tool_name == "create_document":
                    step.tool_args["format"] = target_fmt
                    step.description = f"Create {target_fmt.upper()} report '{step.tool_args.get('title', 'report')}'"
                    modified_any = True

        # 3. Output folder adjustment
        for folder_name in ("documents", "downloads", "desktop", "workspace"):
            if folder_name in lower_fb and any(w in lower_fb for w in ("folder", "save", "into", "in", "to")):
                updated_param = False
                for p in new_params:
                    if p.name == "folder":
                        p.default_value = folder_name
                        updated_param = True
                for step in new_steps:
                    if "folder" in step.tool_args and not str(step.tool_args["folder"]).startswith("{{"):
                        step.tool_args["folder"] = folder_name
                if updated_param or any("folder" in s.tool_args for s in new_steps):
                    modified_any = True
                break

        # 4. Organization mode adjustment (e.g. "organize by date" vs "by type")
        if "by date" in lower_fb or "by month" in lower_fb:
            for step in new_steps:
                if step.tool_name == "organize_folder":
                    step.tool_args["mode"] = "by_date"
                    step.description = f"Organize folder by date ({step.tool_args.get('folder', 'target')})"
                    modified_any = True
        elif "by type" in lower_fb or "by extension" in lower_fb:
            for step in new_steps:
                if step.tool_name == "organize_folder":
                    step.tool_args["mode"] = "by_type"
                    step.description = f"Organize folder by file type ({step.tool_args.get('folder', 'target')})"
                    modified_any = True

        # 5. General annotation if feedback described a custom adjustment on the last/failed step
        if not modified_any and new_steps:
            idx = len(new_steps) - 1
            if workflow.last_error:
                for i, s in enumerate(new_steps):
                    if s.tool_name in (workflow.last_error or ""):
                        idx = i
                        break
            target_step = new_steps[idx]
            target_step.description = f"{target_step.description} [Updated: {clean_fb[:80]}]"
            if target_step.tool_name == "create_document" and "content" in target_step.tool_args:
                target_step.tool_args["content"] = f"{target_step.tool_args['content']}\nNote: {clean_fb}"
            modified_any = True

        versions = self.store.list_versions(workflow.workflow_id)
        next_version = max((v.version for v in versions), default=workflow.version) + 1
        now_iso = utc_now_iso()

        proposed = WorkflowVersionRecord(
            workflow_id=workflow.workflow_id,
            version=next_version,
            name=workflow.name,
            description=workflow.description,
            created_at=workflow.created_at,
            updated_at=now_iso,
            required_tools=list(dict.fromkeys(s.tool_name for s in new_steps)),
            input_parameters=new_params,
            steps=new_steps,
            preconditions=list(workflow.preconditions),
            expected_outcomes=[s.expected_outcome for s in new_steps],
            permission_requirements=list(workflow.permission_requirements),
            verification_strategy=workflow.verification_strategy,
            trigger_phrases=list(workflow.trigger_phrases),
            approved=False,
            is_active=False,
            source="adaptive_feedback",
            success_count=workflow.success_count,
            failure_count=workflow.failure_count,
            last_error=workflow.last_error,
            change_note=f"Proposed adjustment: {clean_fb[:140]}",
            metadata={**workflow.metadata, "parent_version": workflow.version},
        )
        self.store.save_workflow(proposed)
        diff = compute_workflow_diff(workflow, proposed)
        return proposed, diff
