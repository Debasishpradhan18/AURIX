"""M9.3 Intelligent Recovery Planning & M9.4 Bounded Retry + Alternative Tool Selection."""

from __future__ import annotations

import json
from typing import Any

from aurix.actions import ActionResult
from aurix.planner.replanner import DynamicReplanner
from aurix.planner.task_models import ExecutionPlan, PlanStep
from aurix.planner.validator import PlanValidator
from aurix.recovery.memory import RecoveryMemoryStore
from aurix.recovery.models import (
    FailureCategory,
    FailureSignal,
    RecoveryPlan,
    RootCauseReport,
)
from aurix.tools.registry import ToolRegistry


def _sig(tool_name: str, args: dict[str, Any]) -> tuple[str, str]:
    return (tool_name, json.dumps(args, sort_keys=True, default=str))


class RecoveryPlanner:
    """Combines RCA, Recovery Memory, bounded retries & validated alternative tools safely."""

    def __init__(
        self,
        registry: ToolRegistry,
        validator: PlanValidator,
        *,
        base_replanner: DynamicReplanner | None = None,
        recovery_memory: RecoveryMemoryStore | None = None,
        max_plan_recoveries: int = 3,
        max_backoff_seconds: float = 1.5,
    ) -> None:
        self.registry = registry
        self.validator = validator
        self.base_replanner = base_replanner or DynamicReplanner(registry, validator)
        self.recovery_memory = recovery_memory
        self.max_plan_recoveries = max(1, int(max_plan_recoveries))
        self.max_backoff_seconds = max(0.05, float(max_backoff_seconds))

    def plan_recovery(
        self,
        plan: ExecutionPlan,
        step: PlanStep,
        signal: FailureSignal,
        rca: RootCauseReport,
        result: ActionResult,
        *,
        tried_signatures: set[tuple[str, str]],
        prior_retries_for_step: int = 0,
    ) -> RecoveryPlan:
        """Select the safest bounded recovery path without bypassing policy or repeating failures."""
        # 1. Policy/security blocks are never bypassed
        if not rca.is_recoverable or rca.category == FailureCategory.POLICY_VIOLATION:
            return RecoveryPlan(
                strategy="ABORT_SAFELY",
                reason=rca.root_cause,
                should_rollback_checkpoint=False,
            )

        # 2. Explicit user approval required
        if rca.recommended_strategy == "ASK_USER_APPROVAL":
            return RecoveryPlan(
                strategy="ASK_USER_APPROVAL",
                reason=rca.root_cause,
                requires_approval=True,
            )

        # 3. Respect global plan recovery ceiling to prevent infinite recovery loops
        if plan.replan_count >= self.max_plan_recoveries:
            return RecoveryPlan(
                strategy="ABORT_SAFELY",
                reason=f"Recovery limit ({self.max_plan_recoveries}) reached: {rca.root_cause}",
                should_rollback_checkpoint=True,
            )

        # 4. Consult M9.7 Recovery Memory to see what previously succeeded for this category/tool
        memory_hints: list[dict[str, Any]] = []
        if self.recovery_memory is not None:
            memory_hints = self.recovery_memory.get_preferred_recoveries(
                category=signal.category.value,
                tool_name=signal.tool_name,
                error_code=signal.error_code,
            )
        preferred_tools = [h["recovery_tool"] for h in memory_hints if h.get("recovery_tool")]

        # 5. Bounded exponential-backoff retry for transient failures on first attempt
        max_retries = max(0, int(step.retry_policy.max_retries))
        if (
            rca.recommended_strategy == "RETRY_WITH_BACKOFF"
            and prior_retries_for_step < max_retries
            and signal.category
            in {
                FailureCategory.TIMEOUT,
                FailureCategory.NETWORK_ERROR,
                FailureCategory.RESOURCE_PRESSURE,
                FailureCategory.BROWSER_ERROR,
            }
        ):
            backoff = min(self.max_backoff_seconds, 0.2 * (2 ** prior_retries_for_step))
            return RecoveryPlan(
                strategy="RETRY_WITH_BACKOFF",
                reason=f"Transient {signal.category.value}; bounded retry #{prior_retries_for_step + 1} in {backoff:.2f}s.",
                backoff_seconds=backoff,
            )

        # 6. Alternative validated tool sequence (prioritizing tools proven in Recovery Memory)
        candidates = self._build_alternative_steps(plan, step, signal, result)
        if preferred_tools:
            candidates.sort(
                key=lambda st: (preferred_tools.index(st.tool_name) if st.tool_name in preferred_tools else 999)
            )

        valid_alt: PlanStep | None = None
        for cand in candidates:
            if _sig(cand.tool_name, cand.tool_args) in tried_signatures:
                continue
            temp = ExecutionPlan(
                plan_id=f"{plan.plan_id}-reccheck",
                objective=plan.objective,
                intent_category=plan.intent_category,
                steps=[cand],
            )
            if self.validator.validate(temp).valid:
                valid_alt = cand
                break

        if valid_alt is not None:
            used_mem = valid_alt.tool_name in preferred_tools
            strategy = (
                "ADJUST_PARAMETERS"
                if valid_alt.tool_name == step.tool_name
                else (
                    "RELOAD_OR_REFOCUS"
                    if valid_alt.tool_name == "manage_window"
                    else "SWITCH_ALTERNATIVE_TOOL"
                )
            )
            return RecoveryPlan(
                strategy=strategy,
                reason=f"{rca.root_cause} Switching to validated recovery step: {valid_alt.description}.",
                alternative_steps=[valid_alt],
                from_recovery_memory=used_mem,
            )

        return RecoveryPlan(
            strategy="ABORT_SAFELY",
            reason=f"No un-tried valid recovery alternative remains for '{step.description}': {rca.root_cause}",
            should_rollback_checkpoint=True,
        )

    def _build_alternative_steps(
        self,
        plan: ExecutionPlan,
        step: PlanStep,
        signal: FailureSignal,
        result: ActionResult,
    ) -> list[PlanStep]:
        alt_id = f"{step.step_id}_rec{plan.replan_count + 1}"
        tool = step.tool_name
        args = dict(step.tool_args)
        candidates: list[PlanStep] = []

        # Include M5 DynamicReplanner baseline candidates first
        base_alt = self.base_replanner.create_alternative_step(
            plan,
            step,
            result,
            tried_signatures=set(),
        )
        if base_alt is not None:
            base_alt.step_id = alt_id
            candidates.append(base_alt)

        # M9 Extended recovery routes:
        # 1. Browser navigation/search timeout or crash -> try alternative browser engine
        if tool in {"browser_open_url", "browser_search_google"} and signal.category in {
            FailureCategory.BROWSER_ERROR,
            FailureCategory.TIMEOUT,
            FailureCategory.RESOURCE_PRESSURE,
        }:
            cur_browser = str(args.get("browser", "auto")).lower()
            for alt_b in ("edge", "chrome", "brave", "chromium"):
                if alt_b == cur_browser:
                    continue
                candidates.append(
                    PlanStep(
                        step_id=alt_id,
                        description=f"Retry {tool} using fallback browser '{alt_b}'",
                        tool_name=tool,
                        tool_args={**args, "browser": alt_b},
                        depends_on=list(step.depends_on),
                        expected_outcome=step.expected_outcome,
                        spoken_progress=f"Browser encountered an error; retrying with {alt_b}.",
                        timeout_seconds=max(step.timeout_seconds, 25.0),
                    )
                )

        # 2. Spreadsheet analysis failed -> fall back to read_document to extract raw file content safely
        if tool == "analyze_spreadsheet" and self.registry.get("read_document"):
            candidates.append(
                PlanStep(
                    step_id=alt_id,
                    description=f"Read raw spreadsheet file '{args.get('path_or_query', '')}' via read_document",
                    tool_name="read_document",
                    tool_args={
                        "path_or_query": args.get("path_or_query", ""),
                        "folder": args.get("folder", "documents"),
                    },
                    depends_on=list(step.depends_on),
                    expected_outcome="Extracted readable spreadsheet text for analysis.",
                    spoken_progress="Spreadsheet parsing failed; reading the raw file directly instead.",
                )
            )

        # 3. Direct read_document missed folder -> search across alternate authorized folders
        if tool == "read_document" and signal.category == FailureCategory.FILE_NOT_FOUND and self.registry.get("search_files"):
            cur_folder = str(args.get("folder", "documents")).lower()
            for alt_folder in ("documents", "downloads", "desktop", "workspace"):
                if alt_folder == cur_folder:
                    continue
                candidates.append(
                    PlanStep(
                        step_id=alt_id,
                        description=f"Read '{args.get('path_or_query', '')}' from '{alt_folder}'",
                        tool_name="read_document",
                        tool_args={**args, "folder": alt_folder},
                        depends_on=list(step.depends_on),
                        expected_outcome=f"Read file from {alt_folder}.",
                        spoken_progress=f"Checking your {alt_folder} folder for that document.",
                    )
                )

        # 4. UI mismatch -> refocus target window before interacting
        if tool == "interact_ui" and signal.category == FailureCategory.UI_MISMATCH and self.registry.get("manage_window"):
            win = str(args.get("expected_window", "")).strip()
            if win:
                candidates.append(
                    PlanStep(
                        step_id=alt_id,
                        description=f"Refocus '{win}' window cleanly",
                        tool_name="manage_window",
                        tool_args={"action": "focus", "target": win},
                        depends_on=list(step.depends_on),
                        expected_outcome=f"Window '{win}' focused.",
                        spoken_progress=f"Window focus shifted; refocusing {win}.",
                    )
                )

        return candidates
