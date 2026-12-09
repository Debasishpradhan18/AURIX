"""M7.3 Workflow Extraction Engine and M7.9 Controlled Workflow Optimization."""

from __future__ import annotations

import copy
import json
import re
from typing import Any
import uuid

from aurix.approvals import ApprovalPolicy
from aurix.memory.extractor import contains_secret_pattern
from aurix.memory.models import utc_now_iso
from aurix.planner.task_models import PlanStep
from aurix.security import redact_secrets
from aurix.tools.registry import ToolRegistry
from aurix.workflows.models import (
    ObservationSession,
    RecognizedAction,
    WorkflowDiff,
    WorkflowParameter,
    WorkflowStepSpec,
    WorkflowVersionRecord,
)


_ACTION_TO_TOOL: dict[tuple[str, str], str] = {
    ("Windows", "open_app"): "open_app",
    ("Windows", "window_control"): "manage_window",
    ("Windows", "audio_control"): "control_volume",
    ("Browser", "navigate"): "browser_open_url",
    ("Browser", "search"): "browser_search_google",
    ("Browser", "tab_manage"): "browser_manage_tabs",
    ("Browser", "browser_interact"): "browser_interact",
    ("Browser", "play_media"): "youtube_play",
    ("Browser", "media_control"): "youtube_control",
    ("FileSystem", "open_folder"): "open_folder",
    ("FileSystem", "select_file"): "search_files",
    ("FileSystem", "organize_files"): "organize_folder",
    ("Document", "load_document"): "read_document",
    ("Document", "create_document"): "create_document",
    ("Document", "create_note"): "create_note",
    ("Presentation", "create_presentation"): "create_presentation",
    ("Spreadsheet", "analyze_spreadsheet"): "analyze_spreadsheet",
    ("Spreadsheet", "filter_data"): "analyze_spreadsheet",
    ("Spreadsheet", "generate_chart"): "analyze_spreadsheet",
    ("DesktopUI", "ui_interact"): "interact_ui",
}


def _slug_id(prefix: str = "wf") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:10]}"


class WorkflowExtractor:
    """Converts observed actions into validated, parameterized, non-script workflows."""

    def __init__(
        self,
        registry: ToolRegistry | None = None,
        *,
        approval_policy: ApprovalPolicy | None = None,
        secrets_to_redact: tuple[str, ...] = (),
    ) -> None:
        self.registry = registry
        self.approval_policy = approval_policy or ApprovalPolicy()
        self.secrets_to_redact = secrets_to_redact

    def _map_tool(self, action: RecognizedAction) -> tuple[str | None, dict[str, Any]]:
        """Map a RecognizedAction strictly onto an approved registered tool and safe arguments."""
        tool_name = action.tool_name
        if not tool_name:
            tool_name = _ACTION_TO_TOOL.get((action.application, action.action_type))
        if not tool_name:
            # Flexible secondary match by action_type alone
            for (_, a_type), t_name in _ACTION_TO_TOOL.items():
                if a_type == action.action_type:
                    tool_name = t_name
                    break

        if not tool_name:
            return None, {}
        if self.registry is not None and self.registry.get(tool_name) is None:
            return None, {}

        args = dict(action.parameters)
        # Fill sensible missing required parameters from target_element cleanly
        if tool_name == "open_app" and "app_name" not in args:
            args["app_name"] = action.target_element
        elif tool_name == "open_folder" and "folder" not in args:
            args["folder"] = action.target_element.lower()
        elif tool_name == "organize_folder" and "folder" not in args:
            args["folder"] = action.target_element.lower()
        elif tool_name == "search_files" and "query" not in args:
            args["query"] = action.target_element
        elif tool_name in {"read_document", "analyze_spreadsheet"} and "path_or_query" not in args:
            args["path_or_query"] = action.target_element
        elif tool_name == "browser_open_url" and "url" not in args:
            args["url"] = action.target_element
        elif tool_name == "browser_search_google" and "query" not in args:
            args["query"] = action.target_element
        elif tool_name == "youtube_play" and "query" not in args:
            args["query"] = action.target_element

        # Never preserve secret values or raw confirmation overrides silently
        clean_args: dict[str, Any] = {}
        for k, v in args.items():
            if k == "confirmed":
                continue
            if isinstance(v, str):
                if contains_secret_pattern(v):
                    return None, {}
                clean_args[k] = redact_secrets(v, self.secrets_to_redact)
            else:
                clean_args[k] = v
        return tool_name, clean_args

    @staticmethod
    def _is_redundant_noise(prev: tuple[str, dict[str, Any]] | None, cur: tuple[str, dict[str, Any]]) -> bool:
        if prev is None:
            return False
        prev_tool, prev_args = prev
        cur_tool, cur_args = cur
        # Exact back-to-back duplicate of read/open/navigation actions
        if prev_tool == cur_tool and prev_args == cur_args and cur_tool in {
            "open_app",
            "open_folder",
            "browser_open_url",
            "search_files",
            "read_document",
            "manage_window",
        }:
            return True
        # Window focus noise immediately before UI interaction targeting same window
        if cur_tool == "manage_window" and cur_args.get("action") == "list":
            return True
        return False

    def extract_workflow(
        self,
        session: ObservationSession,
        *,
        name: str | None = None,
        description: str | None = None,
        user_preferences: dict[str, Any] | None = None,
    ) -> tuple[WorkflowVersionRecord | None, list[str]]:
        """Extract a clean, reusable, parameterized WorkflowVersionRecord from an ObservationSession."""
        warnings: list[str] = []
        raw_steps: list[tuple[RecognizedAction, str, dict[str, Any]]] = []
        last_sig: tuple[str, dict[str, Any]] | None = None

        for act in session.actions:
            if act.confidence < 0.45:
                warnings.append(f"Skipped low-confidence action '{act.target_element}'.")
                continue
            tool_name, args = self._map_tool(act)
            if not tool_name:
                warnings.append(
                    f"Action '{act.action_type}' on '{act.application}' does not map to an approved tool; skipped."
                )
                continue
            sig = (tool_name, args)
            if self._is_redundant_noise(last_sig, sig):
                continue
            raw_steps.append((act, tool_name, args))
            last_sig = sig

        if not raw_steps:
            warnings.append("No valid executable actions were captured in this observation session.")
            return None, warnings

        # Identify reusable parameters across steps
        param_map: dict[str, WorkflowParameter] = {}
        preconditions: list[str] = []
        permission_reqs: list[str] = []
        required_tools: list[str] = []
        expected_outcomes: list[str] = []
        steps: list[WorkflowStepSpec] = []

        def _ensure_param(param_name: str, desc: str, default_val: Any, ptype: str = "string") -> None:
            if param_name not in param_map and default_val is not None and str(default_val).strip():
                param_map[param_name] = WorkflowParameter(
                    name=param_name,
                    description=desc,
                    param_type=ptype,
                    default_value=default_val,
                    required=False,
                )

        # Apply learned/user preference defaults where missing
        pref_browser = str((user_preferences or {}).get("preferred_browser") or "").strip().lower()
        pref_folder = str((user_preferences or {}).get("preferred_save_location") or "").lower()

        for idx, (act, tool_name, args) in enumerate(raw_steps, start=1):
            step_id = f"s{idx}"
            if tool_name not in required_tools:
                required_tools.append(tool_name)

            parameterized_args = dict(args)
            if "folder" in parameterized_args and parameterized_args["folder"]:
                _ensure_param(
                    "folder",
                    "Target authorized folder (e.g. downloads, documents, desktop, workspace).",
                    parameterized_args["folder"],
                )
                parameterized_args["folder"] = "{{input.folder}}"
                if "Authorized folder exists" not in preconditions:
                    preconditions.append("Target authorized folder exists and is accessible")

            if tool_name in {"analyze_spreadsheet", "read_document"} and "path_or_query" in parameterized_args:
                raw_pq = str(parameterized_args["path_or_query"])
                if not raw_pq.startswith("{{"):
                    _ensure_param(
                        "file",
                        "Target file name or query inside the authorized folder.",
                        raw_pq,
                    )
                    parameterized_args["path_or_query"] = "{{input.file}}"
                    preconditions.append("Target dataset/document exists in the authorized folder")

            if tool_name in {"browser_search_google", "youtube_play"} and "query" in parameterized_args:
                _ensure_param("query", "Search query or topic.", parameterized_args["query"])
                parameterized_args["query"] = "{{input.query}}"
                if pref_browser in {"chrome", "edge", "brave", "chromium"} and "browser" not in parameterized_args:
                    parameterized_args["browser"] = pref_browser

            if tool_name in {"create_document", "create_presentation"} and "title" in parameterized_args:
                _ensure_param("title", "Output file title.", parameterized_args["title"])
                parameterized_args["title"] = "{{input.title}}"
                if "folder" not in parameterized_args and pref_folder:
                    for cand in ("desktop", "downloads", "workspace", "documents"):
                        if cand in pref_folder:
                            parameterized_args["folder"] = cand
                            break

            if tool_name == "open_app" and parameterized_args.get("app_name"):
                app_req = f"Application '{parameterized_args['app_name']}' is installed"
                if app_req not in preconditions:
                    preconditions.append(app_req)

            depends_on = [f"s{idx - 1}"] if idx > 1 else []
            desc = self._describe_step(act, tool_name, args)
            expected = act.expected_result or f"{tool_name} succeeds and verifies postcondition"
            expected_outcomes.append(expected)

            eval_step = PlanStep(
                step_id=step_id,
                description=desc,
                tool_name=tool_name,
                tool_args=parameterized_args,
                depends_on=depends_on,
            )
            decision = self.approval_policy.evaluate_step(eval_step)
            needs_approval = bool(decision.requires_approval or tool_name == "organize_folder")
            if needs_approval and decision.reason:
                permission_reqs.append(decision.reason)
            elif tool_name == "organize_folder":
                permission_reqs.append("Confirm file moves inside the target authorized folder")

            for pc in act.preconditions:
                if pc not in preconditions:
                    preconditions.append(pc)

            steps.append(
                WorkflowStepSpec(
                    step_id=step_id,
                    description=desc,
                    tool_name=tool_name,
                    tool_args=parameterized_args,
                    depends_on=depends_on,
                    preconditions=list(act.preconditions),
                    expected_outcome=expected,
                    requires_approval=needs_approval,
                    verification_strategy="verify_artifacts_and_postconditions",
                )
            )

        now_iso = utc_now_iso()
        wf_name = (name or session.label or "Learned Workflow").strip()[:100]
        wf_desc = (
            description
            or f"Learned workflow '{wf_name}' with {len(steps)} validated step(s): "
            + ", ".join(s.tool_name for s in steps)
        )
        dedup_pre = list(dict.fromkeys(preconditions))
        dedup_perms = list(dict.fromkeys(permission_reqs))

        record = WorkflowVersionRecord(
            workflow_id=_slug_id("wf"),
            version=1,
            name=wf_name,
            description=wf_desc,
            created_at=now_iso,
            updated_at=now_iso,
            required_tools=required_tools,
            input_parameters=list(param_map.values()),
            steps=steps,
            preconditions=dedup_pre,
            expected_outcomes=expected_outcomes,
            permission_requirements=dedup_perms,
            verification_strategy="step_postconditions_and_artifacts",
            trigger_phrases=[wf_name.lower()],
            approved=True,
            is_active=True,
            source="learned_demonstration",
            change_note="Extracted from explicit user demonstration",
            metadata={
                "session_id": session.session_id,
                "excluded_sensitive_count": session.excluded_sensitive_count,
            },
        )
        return record, warnings

    @staticmethod
    def _describe_step(act: RecognizedAction, tool_name: str, args: dict[str, Any]) -> str:
        target = act.target_element or args.get("app_name") or args.get("folder") or tool_name
        if tool_name == "organize_folder":
            return f"Organize files inside folder '{args.get('folder', target)}'"
        if tool_name == "analyze_spreadsheet":
            return f"Analyze spreadsheet '{args.get('path_or_query', target)}'"
        if tool_name == "create_document":
            return f"Create and verify document '{args.get('title', target)}'"
        if tool_name == "create_presentation":
            return f"Create and verify presentation '{args.get('title', target)}'"
        if tool_name == "open_app":
            return f"Open application '{args.get('app_name', target)}'"
        if tool_name == "read_document":
            return f"Read document '{args.get('path_or_query', target)}'"
        if tool_name == "search_files":
            return f"Search for '{args.get('query', target)}' in '{args.get('folder', 'documents')}'"
        return f"Execute {tool_name} on '{target}'"

    # ------------------------------------------------------------------
    # M7.9 Controlled Workflow Optimization (Approval-Required)
    # ------------------------------------------------------------------

    def optimize_workflow(
        self,
        workflow: WorkflowVersionRecord,
    ) -> tuple[WorkflowVersionRecord, WorkflowDiff] | None:
        """Identify redundant navigation, duplicate entry, or mergeable steps; return draft v+1 & diff."""
        original_steps = workflow.steps
        if len(original_steps) < 2:
            return None

        optimized: list[WorkflowStepSpec] = []
        opened_targets: set[str] = set()
        notes: list[str] = []

        for step in original_steps:
            sig = (step.tool_name, json.dumps(step.tool_args, sort_keys=True, default=str))
            # 1. Remove duplicate consecutive step with identical tool + args
            if optimized and (
                optimized[-1].tool_name == step.tool_name
                and optimized[-1].tool_args == step.tool_args
            ):
                notes.append(f"Removed duplicate '{step.description}'")
                continue

            # 2. Remove redundant repeat open_app / open_folder / browser_open_url on already opened target
            if step.tool_name in {"open_app", "open_folder", "browser_open_url"}:
                key = f"{step.tool_name}:{sig[1]}"
                if key in opened_targets:
                    notes.append(f"Removed redundant navigation '{step.description}'")
                    continue
                opened_targets.add(key)

            # 3. Combine redundant read_document right before analyze_spreadsheet for the exact same file
            if (
                step.tool_name == "analyze_spreadsheet"
                and optimized
                and optimized[-1].tool_name == "read_document"
                and optimized[-1].tool_args.get("path_or_query") == step.tool_args.get("path_or_query")
            ):
                removed = optimized.pop()
                notes.append(
                    f"Merged '{removed.description}' directly into '{step.description}'"
                )

            optimized.append(copy.deepcopy(step))

        if len(optimized) == len(original_steps):
            return None

        # Re-number sequential step_ids and dependencies cleanly
        id_map: dict[str, str] = {}
        for idx, step in enumerate(optimized, start=1):
            new_id = f"s{idx}"
            id_map[step.step_id] = new_id
            step.step_id = new_id
        for idx, step in enumerate(optimized):
            step.depends_on = [optimized[idx - 1].step_id] if idx > 0 else []

        now_iso = utc_now_iso()
        new_ver = WorkflowVersionRecord(
            workflow_id=workflow.workflow_id,
            version=workflow.version + 1,
            name=workflow.name,
            description=workflow.description,
            created_at=workflow.created_at,
            updated_at=now_iso,
            required_tools=list(dict.fromkeys(s.tool_name for s in optimized)),
            input_parameters=copy.deepcopy(workflow.input_parameters),
            steps=optimized,
            preconditions=list(workflow.preconditions),
            expected_outcomes=[s.expected_outcome for s in optimized],
            permission_requirements=list(workflow.permission_requirements),
            verification_strategy=workflow.verification_strategy,
            trigger_phrases=list(workflow.trigger_phrases),
            approved=False,  # Must be explicitly approved before replacing active version
            is_active=False,
            source="controlled_optimization",
            success_count=workflow.success_count,
            failure_count=workflow.failure_count,
            last_error=workflow.last_error,
            change_note="; ".join(notes),
            metadata=dict(workflow.metadata),
        )
        diff = compute_workflow_diff(workflow, new_ver)
        return new_ver, diff


def compute_workflow_diff(
    old_wf: WorkflowVersionRecord,
    new_wf: WorkflowVersionRecord,
) -> WorkflowDiff:
    """Compute a readable structured diff between two versions of the same workflow."""
    old_by_idx = old_wf.steps
    new_by_idx = new_wf.steps

    added: list[dict[str, Any]] = []
    removed: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []

    old_sigs = [(s.tool_name, s.tool_args, s.description) for s in old_by_idx]
    new_sigs = [(s.tool_name, s.tool_args, s.description) for s in new_by_idx]

    min_len = min(len(old_by_idx), len(new_by_idx))
    for idx in range(min_len):
        o = old_by_idx[idx]
        n = new_by_idx[idx]
        if (o.tool_name, o.tool_args, o.description) != (n.tool_name, n.tool_args, n.description):
            modified.append(
                {
                    "position": idx + 1,
                    "old": {"tool": o.tool_name, "args": o.tool_args, "description": o.description},
                    "new": {"tool": n.tool_name, "args": n.tool_args, "description": n.description},
                }
            )
    if len(new_by_idx) > len(old_by_idx):
        for s in new_by_idx[len(old_by_idx) :]:
            added.append(s.to_dict())
    elif len(old_by_idx) > len(new_by_idx):
        for s in old_by_idx[len(new_by_idx) :]:
            removed.append(s.to_dict())

    param_changes: list[str] = []
    old_p = {p.name: p.default_value for p in old_wf.input_parameters}
    new_p = {p.name: p.default_value for p in new_wf.input_parameters}
    for key in sorted(set(old_p) | set(new_p)):
        if old_p.get(key) != new_p.get(key):
            param_changes.append(f"{key}: {old_p.get(key)!r} -> {new_p.get(key)!r}")

    summary = (
        f"Compare v{old_wf.version} ({len(old_sigs)} step(s)) -> "
        f"v{new_wf.version} ({len(new_sigs)} step(s)): "
        f"{len(modified)} modified, {len(added)} added, {len(removed)} removed."
    )
    if new_wf.change_note:
        summary += f" Reason: {new_wf.change_note}"

    return WorkflowDiff(
        workflow_id=old_wf.workflow_id,
        from_version=old_wf.version,
        to_version=new_wf.version,
        summary=summary,
        added_steps=added,
        removed_steps=removed,
        modified_steps=modified,
        parameter_changes=param_changes,
    )
