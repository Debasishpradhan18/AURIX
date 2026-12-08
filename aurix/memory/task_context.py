"""In-session short-term context manager (active task state, turn rolling summary, and follow-up references)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
import re
from typing import Any

from aurix.actions import ActionResult
from aurix.planner.task_models import ExecutionPlan
from aurix.security import redact_secrets


_PLACEHOLDER_RE = re.compile(r"\{\{([A-Za-z0-9_-]+)\.([A-Za-z0-9_.-]+)\}\}")


@dataclass(slots=True)
class TaskContextManager:
    """Tracks short-term conversation context, active task state, and object references."""

    secrets_to_redact: tuple[str, ...] = ()
    active_plan: ExecutionPlan | None = None
    step_outputs: dict[str, dict[str, Any]] = field(default_factory=dict)
    recent_turns: deque[tuple[str, str]] = field(default_factory=lambda: deque(maxlen=12))
    execution_logs: list[dict[str, Any]] = field(default_factory=list)
    paused_reason: str | None = None
    current_objective: str | None = None
    conversation_summary: str = ""
    referenced_objects: dict[str, str] = field(default_factory=dict)
    max_summary_chars: int = 900

    def set_plan(self, plan: ExecutionPlan) -> None:
        """Start tracking a new ExecutionPlan for the current session."""
        self.active_plan = plan
        self.current_objective = plan.objective
        self.step_outputs.clear()
        self.paused_reason = None

    def record_turn(self, role: str, text: str) -> None:
        """Store a concise in-session turn with secret redaction and rolling summarization."""
        safe = redact_secrets(text.strip(), self.secrets_to_redact)
        if not safe:
            return

        # Compact oldest turn into rolling summary when deque is full
        if self.recent_turns.maxlen and len(self.recent_turns) >= self.recent_turns.maxlen:
            old_role, old_text = self.recent_turns[0]
            self._append_to_summary(f"{old_role}: {old_text[:120]}")

        self.recent_turns.append((role, safe[:400]))

    def _append_to_summary(self, snippet: str) -> None:
        combined = f"{self.conversation_summary} | {snippet}".strip(" |") if self.conversation_summary else snippet
        if len(combined) > self.max_summary_chars:
            # Keep the most recent portion at sentence/separator boundary
            trimmed = combined[-self.max_summary_chars :]
            sep = trimmed.find(" | ")
            combined = trimmed[sep + 3 :] if sep != -1 else trimmed
        self.conversation_summary = combined

    def summarize_turns(self) -> str:
        """Return a compact short-term summary combining rolling summary and active turns."""
        parts: list[str] = []
        if self.conversation_summary:
            parts.append(f"Earlier in session: {self.conversation_summary}")
        if self.recent_turns:
            tail = [f"{r}: {t[:120]}" for r, t in list(self.recent_turns)[-4:]]
            parts.append("Recent turns: " + " | ".join(tail))
        return "\n".join(parts)

    def record_step_result(self, step_id: str, result: ActionResult) -> None:
        """Store observable outputs/artifacts for dependent step resolution and follow-ups."""
        first_artifact = result.artifact_paths[0] if result.artifact_paths else ""
        extracted_text = (
            result.evidence.get("text")
            or result.evidence.get("summary")
            or result.evidence.get("visible_text_excerpt")
            or result.message
        )
        summary_lines = []
        if "results" in result.evidence and isinstance(result.evidence["results"], list):
            for item in result.evidence["results"][:5]:
                if isinstance(item, dict):
                    summary_lines.append(f"- {item.get('title', '')} ({item.get('url', '')})")
        summary_text = "\n".join(summary_lines) if summary_lines else str(extracted_text)

        self.step_outputs[step_id] = {
            "status": result.status,
            "message": result.message,
            "first_artifact": first_artifact,
            "text": str(extracted_text),
            "summary": summary_text,
            "evidence": dict(result.evidence),
        }

        # Update follow-up object references safely
        if first_artifact:
            self.referenced_objects["last_file"] = first_artifact
        if result.evidence.get("app_name"):
            self.referenced_objects["last_app"] = str(result.evidence["app_name"])
        if result.evidence.get("url"):
            self.referenced_objects["last_url"] = str(result.evidence["url"])
        if result.evidence.get("query"):
            self.referenced_objects["last_query"] = str(result.evidence["query"])

        self.execution_logs.append(
            {
                "step_id": step_id,
                "tool": result.tool_name,
                "status": result.status,
                "message": redact_secrets(result.message, self.secrets_to_redact),
                "artifacts": list(result.artifact_paths),
                "error_code": result.error_code,
            }
        )

    def resolve_args(self, raw_args: dict[str, Any]) -> dict[str, Any]:
        """Resolve `{{step_id.field}}` placeholders using outputs recorded from completed steps."""
        resolved: dict[str, Any] = {}
        for key, val in raw_args.items():
            if isinstance(val, str):
                def _sub(match: re.Match[str]) -> str:
                    sid, field_name = match.group(1), match.group(2)
                    data = self.step_outputs.get(sid, {})
                    if field_name in data and data[field_name] is not None:
                        return str(data[field_name])
                    ev = data.get("evidence", {})
                    if isinstance(ev, dict) and field_name in ev:
                        return str(ev[field_name])
                    return match.group(0)

                resolved[key] = _PLACEHOLDER_RE.sub(_sub, val)
            else:
                resolved[key] = val
        return resolved

    def build_context_snapshot(self) -> dict[str, Any]:
        """Return compact session snapshot for prompts, tools, and episodic recording."""
        return {
            "current_objective": self.current_objective,
            "conversation_summary": self.conversation_summary,
            "recent_turns": list(self.recent_turns),
            "referenced_objects": dict(self.referenced_objects),
            "active_plan_summary": self.explain_current_state(),
        }

    def explain_current_state(self) -> str:
        """Return a natural-language summary of objective, completed, and pending steps."""
        if self.active_plan is None:
            return "There is no active multi-step task right now."
        plan = self.active_plan
        done = [s.description for s in plan.steps if s.status == "completed"]
        pending = [s.description for s in plan.steps if s.status in {"pending", "running", "approval_required"}]
        parts = [f"Current objective: {plan.objective} (status: {plan.status})."]
        if done:
            parts.append(f"Completed: {', '.join(done)}.")
        if pending:
            parts.append(f"Remaining: {', '.join(pending)}.")
        if self.paused_reason:
            parts.append(f"Paused reason: {self.paused_reason}")
        return " ".join(parts)

    def clear_session(self) -> None:
        """Reset ephemeral short-term state without touching persistent long-term memory."""
        self.active_plan = None
        self.step_outputs.clear()
        self.recent_turns.clear()
        self.execution_logs.clear()
        self.paused_reason = None
        self.current_objective = None
        self.conversation_summary = ""
        self.referenced_objects.clear()
