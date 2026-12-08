"""Autonomous task planner turning IntentAnalysis into a structured ExecutionPlan."""

from __future__ import annotations

import json
import re
from typing import Any, Callable
import uuid

try:
    from google import genai
    from google.genai import types
except ImportError:  # pragma: no cover - optional offline
    genai = None  # type: ignore[assignment]
    types = None  # type: ignore[assignment]

from pydantic import BaseModel, Field

from aurix.config import AurixConfig
from aurix.planner.intent import IntentAnalysis
from aurix.planner.task_models import ExecutionPlan, PlanStep, RetryPolicy, RiskLevel
from aurix.tools.registry import ToolRegistry


class _LLMPlanStepSchema(BaseModel):
    step_id: str
    description: str
    tool_name: str
    tool_args_json: str = "{}"
    depends_on: list[str] = Field(default_factory=list)
    expected_outcome: str = ""
    spoken_progress: str = ""


class _LLMPlanSchema(BaseModel):
    steps: list[_LLMPlanStepSchema]
    missing_info: list[str] = Field(default_factory=list)
    unsupported_reason: str | None = None


class TaskPlanner:
    """Decomposes user objectives into dependency-ordered, typed, verifiable ExecutionPlans."""

    def __init__(
        self,
        registry: ToolRegistry,
        config: AurixConfig | None = None,
        *,
        client_factory: Callable[[AurixConfig], Any] | None = None,
        use_llm: bool = False,
    ) -> None:
        self.registry = registry
        self.config = config
        self._client_factory = client_factory
        self.use_llm = use_llm

    def create_plan(
        self,
        intent: IntentAnalysis,
        *,
        memory_hints: dict[str, Any] | None = None,
    ) -> ExecutionPlan:
        """Build a structured ExecutionPlan using registered tools and optional memory context."""
        plan_id = f"plan-{uuid.uuid4().hex[:10]}"

        if intent.is_unsupported:
            return ExecutionPlan(
                plan_id=plan_id,
                objective=intent.objective,
                intent_category=intent.category,
                status="failed",
                unsupported_reason=intent.unsupported_reason or "Task is unsupported or violates policy.",
            )

        if self.use_llm and self.config is not None and genai is not None and types is not None:
            llm_plan = self._try_llm_plan(plan_id, intent, memory_hints=memory_hints)
            if llm_plan is not None:
                return llm_plan

        steps = self._synthesize_steps(intent, memory_hints=memory_hints)
        if not steps and memory_hints and memory_hints.get("matched_procedure") and not intent.missing_info:
            steps = self._steps_from_procedure(memory_hints["matched_procedure"])
        if not steps and not intent.missing_info:
            return ExecutionPlan(
                plan_id=plan_id,
                objective=intent.objective,
                intent_category=intent.category,
                status="failed",
                unsupported_reason=(
                    f"No registered tools can fulfill objective '{intent.objective}' safely."
                ),
            )

        est = sum(min(s.timeout_seconds, 6.0) for s in steps)
        return ExecutionPlan(
            plan_id=plan_id,
            objective=intent.objective,
            intent_category=intent.category,
            steps=steps,
            status="draft",
            missing_info=list(intent.missing_info),
            estimated_seconds=round(est, 1),
        )

    def _steps_from_procedure(self, proc_dict: dict[str, Any]) -> list[PlanStep]:
        raw_steps = proc_dict.get("steps") or []
        steps: list[PlanStep] = []
        for idx, raw in enumerate(raw_steps, start=1):
            if not isinstance(raw, dict):
                continue
            tool_name = str(raw.get("tool_name", "")).strip()
            spec = self.registry.get(tool_name)
            if spec is None:
                # Never bypass registry if a stored procedure references a missing/unregistered tool
                return []
            steps.append(
                PlanStep(
                    step_id=str(raw.get("step_id") or f"s{idx}"),
                    description=str(raw.get("description") or f"Execute {tool_name}"),
                    tool_name=tool_name,
                    tool_args=dict(raw.get("tool_args") or {}),
                    depends_on=list(raw.get("depends_on") or []),
                    expected_outcome=str(raw.get("expected_outcome") or ""),
                    risk_level=spec.risk_level,
                    timeout_seconds=spec.timeout_seconds or 20.0,
                    spoken_progress=str(raw.get("description") or f"Running {tool_name}"),
                )
            )
        return steps

    def _try_llm_plan(
        self,
        plan_id: str,
        intent: IntentAnalysis,
        *,
        memory_hints: dict[str, Any] | None = None,
    ) -> ExecutionPlan | None:
        assert self.config is not None and genai is not None and types is not None
        try:
            client = (
                self._client_factory(self.config)
                if self._client_factory is not None
                else genai.Client(api_key=self.config.api_key)
            )
            tool_catalog = [
                f"- {name}: {self.registry.get(name).description}"
                for name in self.registry.tool_names
                if self.registry.get(name) is not None
            ]
            memory_block = ""
            if memory_hints:
                memory_block = (
                    f"User preferences & relevant memories: "
                    f"{json.dumps({k: v for k, v in memory_hints.items() if v}, default=str)}\n"
                )
            prompt = (
                f"Objective: {intent.objective}\n"
                f"Intent category: {intent.category}\n"
                f"Entities: {json.dumps(intent.entities)}\n"
                f"{memory_block}"
                f"Allowed tools:\n" + "\n".join(tool_catalog) + "\n"
                "Create a minimal ordered multi-step plan using ONLY the allowed tools above. "
                "Do not emit arbitrary code or shell commands."
            )
            resp = client.models.generate_content(
                model=self.config.vision_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=_LLMPlanSchema,
                ),
            )
            parsed = getattr(resp, "parsed", None) or _LLMPlanSchema.model_validate(json.loads(resp.text))
            steps: list[PlanStep] = []
            for raw in parsed.steps:
                args = json.loads(raw.tool_args_json or "{}")
                if not isinstance(args, dict):
                    args = {}
                spec = self.registry.get(raw.tool_name)
                risk: RiskLevel = spec.risk_level if spec is not None else "high"
                steps.append(
                    PlanStep(
                        step_id=raw.step_id,
                        description=raw.description,
                        tool_name=raw.tool_name,
                        tool_args=args,
                        depends_on=list(raw.depends_on),
                        expected_outcome=raw.expected_outcome or raw.description,
                        risk_level=risk,
                        timeout_seconds=spec.timeout_seconds if (spec and spec.timeout_seconds) else 20.0,
                        spoken_progress=raw.spoken_progress or raw.description,
                    )
                )
            return ExecutionPlan(
                plan_id=plan_id,
                objective=intent.objective,
                intent_category=intent.category,
                steps=steps,
                missing_info=list(parsed.missing_info),
                unsupported_reason=parsed.unsupported_reason,
                estimated_seconds=round(sum(min(s.timeout_seconds, 6.0) for s in steps), 1),
            )
        except Exception:
            return None

    @staticmethod
    def _preferred_folder(ent: dict[str, Any], memory_hints: dict[str, Any] | None, fallback: str = "documents") -> str:
        explicit = str(ent.get("folder", "")).strip().lower()
        if explicit and explicit != fallback:
            return explicit
        if ent.get("folder_explicit"):
            return explicit or fallback
        if memory_hints:
            for source_key in ("preferred_save_location", "authorized_project_directory"):
                val = str(memory_hints.get(source_key) or "").lower()
                for folder_name in ("desktop", "downloads", "workspace", "documents"):
                    if folder_name in val:
                        return folder_name
        return explicit or fallback

    @staticmethod
    def _preferred_browser(memory_hints: dict[str, Any] | None) -> str | None:
        if not memory_hints:
            return None
        raw = str(memory_hints.get("preferred_browser") or "").strip().lower()
        if raw in {"chrome", "edge", "brave", "chromium"}:
            return raw
        return None

    def _synthesize_steps(
        self,
        intent: IntentAnalysis,
        *,
        memory_hints: dict[str, Any] | None = None,
    ) -> list[PlanStep]:
        cat = intent.category
        ent = intent.entities
        pref_browser = self._preferred_browser(memory_hints)

        if cat == "media_playback":
            query = str(ent.get("query", "")).strip()
            if not query:
                return []
            yt_args: dict[str, Any] = {"query": query}
            if pref_browser:
                yt_args["browser"] = pref_browser
            return [
                PlanStep(
                    step_id="s1",
                    description=f"Search YouTube and play '{query}'",
                    tool_name="youtube_play",
                    tool_args=yt_args,
                    expected_outcome="YouTube video playback verified progressing.",
                    spoken_progress=f"I'm opening YouTube to play {query}.",
                    timeout_seconds=25.0,
                )
            ]

        if cat == "calculator_compute":
            expr = str(ent.get("expression", "")).strip()
            if not expr:
                return []
            return [
                PlanStep(
                    step_id="s1",
                    description="Open Windows Calculator",
                    tool_name="open_app",
                    tool_args={"app_name": "Calculator"},
                    expected_outcome="Calculator launched.",
                    spoken_progress="I'm opening Calculator.",
                ),
                PlanStep(
                    step_id="s2",
                    description=f"Enter calculation '{expr}' in Calculator",
                    tool_name="interact_ui",
                    tool_args={"action": "type", "value": expr, "expected_window": "Calculator"},
                    depends_on=["s1"],
                    preconditions=["Calculator window open"],
                    expected_outcome="Calculator display updated with calculation result.",
                    spoken_progress=f"I'm entering {expr.rstrip('=')} in Calculator.",
                ),
            ]

        if cat == "notepad_write":
            topic = str(ent.get("topic", "artificial intelligence")).strip()
            folder = self._preferred_folder(ent, memory_hints, fallback="documents")
            intro = (
                f"Introduction to {topic.title()}\n\n"
                f"{topic.title()} enables computers to learn from data, recognize patterns, "
                f"and assist users with reasoning and automation."
            )
            title = re.sub(r"[^A-Za-z0-9 _-]+", "", topic).strip()[:40] or "AI Introduction"
            return [
                PlanStep(
                    step_id="s1",
                    description="Open Notepad",
                    tool_name="open_app",
                    tool_args={"app_name": "Notepad"},
                    expected_outcome="Notepad launched.",
                    spoken_progress="I'm opening Notepad.",
                ),
                PlanStep(
                    step_id="s2",
                    description=f"Type introduction about {topic} in Notepad",
                    tool_name="interact_ui",
                    tool_args={"action": "type", "value": intro, "expected_window": "Notepad"},
                    depends_on=["s1"],
                    expected_outcome="Text typed into Notepad.",
                    spoken_progress="I'm typing the introduction into Notepad.",
                ),
                PlanStep(
                    step_id="s3",
                    description=f"Save verified document '{title}' in {folder}",
                    tool_name="create_document",
                    tool_args={"title": title, "content": intro, "folder": folder, "format": "txt"},
                    depends_on=["s2"],
                    expected_outcome=f"Verified file saved in {folder}.",
                    spoken_progress=f"I'm saving the verified file in your {folder} folder.",
                ),
            ]

        if cat == "document_summarize":
            query = str(ent.get("query", "report")).strip()
            folder = self._preferred_folder(ent, memory_hints, fallback="documents")
            return [
                PlanStep(
                    step_id="s1",
                    description=f"Search '{folder}' for '{query}'",
                    tool_name="search_files",
                    tool_args={"query": query, "folder": folder},
                    expected_outcome="Matching document located.",
                    spoken_progress=f"I'm searching your {folder} folder for {query}.",
                ),
                PlanStep(
                    step_id="s2",
                    description="Read the located document safely",
                    tool_name="read_document",
                    tool_args={"path_or_query": "{{s1.first_artifact}}", "folder": folder},
                    depends_on=["s1"],
                    preconditions=["Matching file path found by search_files"],
                    expected_outcome="Document text extracted cleanly.",
                    spoken_progress="I found the file and I'm reading its contents.",
                ),
                PlanStep(
                    step_id="s3",
                    description="Save structured summary note in workspace",
                    tool_name="create_note",
                    tool_args={
                        "title": f"Summary - {query[:40]}",
                        "content": "Document Summary:\n{{s2.text}}",
                    },
                    depends_on=["s2"],
                    expected_outcome="Summary saved and verified.",
                    spoken_progress="I'm preparing and saving the summary.",
                ),
            ]

        if cat == "web_research":
            query = str(ent.get("query", "")).strip()
            folder = self._preferred_folder(ent, memory_hints, fallback="documents")
            if not query:
                return []
            search_args: dict[str, Any] = {"query": query}
            if pref_browser:
                search_args["browser"] = pref_browser
            steps = [
                PlanStep(
                    step_id="s1",
                    description=f"Search Google for '{query}'",
                    tool_name="browser_search_google",
                    tool_args=search_args,
                    expected_outcome="Search results retrieved.",
                    spoken_progress=f"I'm searching for {query}.",
                    timeout_seconds=25.0,
                )
            ]
            if ent.get("wants_report"):
                steps.append(
                    PlanStep(
                        step_id="s2",
                        description=f"Compile research report on '{query}'",
                        tool_name="create_document",
                        tool_args={
                            "title": f"Research Report - {query[:40]}",
                            "content": f"Research Report: {query}\n\nFindings:\n{{{{s1.summary}}}}",
                            "folder": folder,
                            "format": "txt",
                        },
                        depends_on=["s1"],
                        expected_outcome=f"Research report saved and verified in {folder}.",
                        spoken_progress="I'm preparing and verifying the research report.",
                    )
                )
            return steps

        if cat == "messaging_draft":
            recipient = str(ent.get("recipient", "")).strip()
            msg_text = str(ent.get("message_text", "")).strip()
            steps = [
                PlanStep(
                    step_id="s1",
                    description="Open WhatsApp desktop application",
                    tool_name="open_app",
                    tool_args={"app_name": "WhatsApp"},
                    expected_outcome="WhatsApp window opened.",
                    spoken_progress="I'm opening WhatsApp.",
                )
            ]
            if recipient:
                steps.extend(
                    [
                        PlanStep(
                            step_id="s2",
                            description=f"Search for contact '{recipient}' in WhatsApp",
                            tool_name="interact_ui",
                            tool_args={
                                "action": "type",
                                "target": "Search",
                                "value": recipient,
                                "expected_window": "WhatsApp",
                            },
                            depends_on=["s1"],
                            expected_outcome=f"Entered contact '{recipient}' into search.",
                            spoken_progress=f"I'm searching for {recipient} in WhatsApp.",
                        ),
                        PlanStep(
                            step_id="s3",
                            description="Type draft message without sending",
                            tool_name="interact_ui",
                            tool_args={
                                "action": "type",
                                "target": "Type a message",
                                "value": msg_text,
                                "expected_window": "WhatsApp",
                            },
                            depends_on=["s2"],
                            expected_outcome="Draft message prepared in compose box without sending.",
                            spoken_progress="I'm typing your draft message without sending it.",
                        ),
                    ]
                )
            return steps

        if cat == "presentation_create":
            topic = str(ent.get("topic", "Python programming")).strip()
            folder = self._preferred_folder(ent, memory_hints, fallback="documents")
            slides_payload = json.dumps(
                [
                    {"title": topic.title(), "bullets": ["Prepared by AURIX", "Key Concepts & Practical Applications"]},
                    {"title": "Core Foundations", "bullets": [f"Overview of {topic}", "Fundamental building blocks", "Why it matters today"]},
                    {"title": "Practical Workflow", "bullets": ["Real-world examples", "Best practices and tooling", "Next steps"]},
                ]
            )
            steps = [
                PlanStep(
                    step_id="s1",
                    description=f"Generate PowerPoint presentation about '{topic}'",
                    tool_name="create_presentation",
                    tool_args={
                        "title": topic.title()[:60],
                        "slides_json": slides_payload,
                        "folder": folder,
                        "open_after": bool(ent.get("verify_open", True)),
                    },
                    expected_outcome=f"Presentation file created, verified, and opened from {folder}.",
                    spoken_progress=f"I'm generating and verifying the presentation about {topic}.",
                    timeout_seconds=20.0,
                )
            ]
            return steps

        if cat == "folder_open":
            folder = str(ent.get("folder", "downloads")).strip()
            return [
                PlanStep(
                    step_id="s1",
                    description=f"Open {folder} folder",
                    tool_name="open_folder",
                    tool_args={"folder": folder},
                    expected_outcome=f"Opened {folder} folder.",
                    spoken_progress=f"I'm opening your {folder} folder.",
                )
            ]

        if cat == "screen_vision":
            return [
                PlanStep(
                    step_id="s1",
                    description="Inspect active screen window (requires permission)",
                    tool_name="inspect_screen",
                    tool_args={"mode": "active_window", "question": str(ent.get("question", "Describe screen")), "confirmed": False},
                    expected_outcome="Screen summarized.",
                    risk_level="medium",
                    requires_approval=True,
                    spoken_progress="I need your permission before reading your screen.",
                )
            ]

        return []
