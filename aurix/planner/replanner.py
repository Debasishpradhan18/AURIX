"""Dynamic replanner generating safe, validated alternatives when a step fails."""

from __future__ import annotations

import json
from typing import Any

from aurix.actions import ActionResult
from aurix.planner.task_models import ExecutionPlan, PlanStep
from aurix.planner.validator import PlanValidator
from aurix.tools.registry import ToolRegistry


def _sig(tool_name: str, args: dict[str, Any]) -> tuple[str, str]:
    return (tool_name, json.dumps(args, sort_keys=True, default=str))


class DynamicReplanner:
    """Finds safe alternative tool paths when an execution step fails."""

    def __init__(self, registry: ToolRegistry, validator: PlanValidator) -> None:
        self.registry = registry
        self.validator = validator

    def create_alternative_step(
        self,
        plan: ExecutionPlan,
        failed_step: PlanStep,
        result: ActionResult,
        *,
        tried_signatures: set[tuple[str, str]],
    ) -> PlanStep | None:
        """Return a validated alternative PlanStep for `failed_step`, or None if unrecoverable."""
        if plan.replan_count >= plan.max_replans:
            return None

        candidates = self._propose_candidates(plan, failed_step, result)
        for cand in candidates:
            if _sig(cand.tool_name, cand.tool_args) in tried_signatures:
                continue
            temp_plan = ExecutionPlan(
                plan_id=f"{plan.plan_id}-replan",
                objective=plan.objective,
                intent_category=plan.intent_category,
                steps=[cand],
            )
            report = self.validator.validate(temp_plan)
            if report.valid:
                return cand
        return None

    def _propose_candidates(
        self,
        plan: ExecutionPlan,
        step: PlanStep,
        result: ActionResult,
    ) -> list[PlanStep]:
        alt_id = f"{step.step_id}_alt{plan.replan_count + 1}"
        tool = step.tool_name
        args = dict(step.tool_args)
        err = result.error_code or ""
        out: list[PlanStep] = []

        # 1. Desktop app unavailable -> offer/open official web version if present.
        if tool == "open_app" and err in {"APP_NOT_INSTALLED", "APP_NOT_DISCOVERED", "LAUNCH_FAILED"}:
            web_url = result.evidence.get("official_web_url")
            if isinstance(web_url, str) and web_url and self.registry.get("browser_open_url"):
                out.append(
                    PlanStep(
                        step_id=alt_id,
                        description=f"Open official web version ({web_url}) in browser",
                        tool_name="browser_open_url",
                        tool_args={"url": web_url},
                        depends_on=list(step.depends_on),
                        expected_outcome=f"Opened {web_url} in browser.",
                        spoken_progress=f"The desktop app wasn't available, so I'm opening the official web version instead.",
                        timeout_seconds=25.0,
                    )
                )

        # 2. File search returned zero matches (or folder missing) -> try other authorized folders.
        if tool == "search_files":
            cur_folder = str(args.get("folder", "downloads")).lower()
            for alt_folder in ("documents", "downloads", "desktop", "workspace"):
                if alt_folder == cur_folder:
                    continue
                out.append(
                    PlanStep(
                        step_id=alt_id,
                        description=f"Search '{alt_folder}' folder for '{args.get('query', '')}'",
                        tool_name="search_files",
                        tool_args={**args, "folder": alt_folder},
                        depends_on=list(step.depends_on),
                        expected_outcome=f"Matching document found in {alt_folder}.",
                        spoken_progress=f"I didn't find it there, so I'm checking your {alt_folder} folder.",
                    )
                )

        # 3. Duplicate note/document/presentation -> append version suffix so existing file stays safe.
        if tool in {"create_note", "create_document", "create_presentation"} and err in {
            "DUPLICATE_NOTE",
            "DUPLICATE_FILE",
        }:
            old_title = str(args.get("title", "AURIX Output")).strip()
            new_title = f"{old_title} v{plan.replan_count + 2}"
            out.append(
                PlanStep(
                    step_id=alt_id,
                    description=f"Save under non-conflicting title '{new_title}'",
                    tool_name=tool,
                    tool_args={**args, "title": new_title},
                    depends_on=list(step.depends_on),
                    expected_outcome=f"Verified file saved as '{new_title}'.",
                    spoken_progress=f"That filename already exists, so I'm saving it as {new_title}.",
                )
            )

        # 4. Desktop UI typing into Notepad/editor failed -> save directly via create_document!
        if tool == "interact_ui" and err in {"UIA_UNAVAILABLE", "ELEMENT_NOT_FOUND", "WINDOW_MISMATCH"}:
            if args.get("action") == "type" and str(args.get("expected_window", "")).lower() == "notepad":
                text_val = str(args.get("value", "")).strip()
                if text_val and self.registry.get("create_document"):
                    out.append(
                        PlanStep(
                            step_id=alt_id,
                            description="Save text directly as verified document in workspace",
                            tool_name="create_document",
                            tool_args={
                                "title": "AURIX Document",
                                "content": text_val,
                                "folder": "documents",
                                "format": "txt",
                            },
                            depends_on=list(step.depends_on),
                            expected_outcome="Text saved and verified in Documents.",
                            spoken_progress="Desktop UI input failed, so I'm saving the verified text directly.",
                        )
                    )
            elif args.get("action") == "scroll" and self.registry.get("browser_interact"):
                out.append(
                    PlanStep(
                        step_id=alt_id,
                        description="Scroll active browser page via Playwright",
                        tool_name="browser_interact",
                        tool_args={"action": "scroll", "value": "down"},
                        depends_on=list(step.depends_on),
                        expected_outcome="Browser page scrolled down.",
                        spoken_progress="Trying browser scroll instead.",
                    )
                )

        # 5. YouTube autoplay blocked -> explicitly resume playback.
        if tool == "youtube_play" and err == "AUTOPLAY_BLOCKED" and self.registry.get("youtube_control"):
            out.append(
                PlanStep(
                    step_id=alt_id,
                    description="Resume paused YouTube player",
                    tool_name="youtube_control",
                    tool_args={"action": "resume"},
                    depends_on=list(step.depends_on),
                    expected_outcome="YouTube video playing.",
                    spoken_progress="Browser autoplay paused the video; I'm resuming playback now.",
                )
            )

        return out
