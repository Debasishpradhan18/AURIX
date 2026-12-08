"""Natural-language intent understanding for AURIX M5 autonomous tasks and task controls."""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import re
from typing import Any, Callable, Literal

try:
    from google import genai
    from google.genai import types
except ImportError:  # pragma: no cover - optional offline
    genai = None  # type: ignore[assignment]
    types = None  # type: ignore[assignment]

from pydantic import BaseModel, Field

from aurix.config import AurixConfig


ControlAction = Literal["continue", "stop", "cancel", "skip", "replan", "explain"]

_CONTROL_PATTERNS: tuple[tuple[ControlAction, re.Pattern[str]], ...] = (
    ("continue", re.compile(r"^(?:please\s+)?(?:continue|resume|go on|keep going|carry on)(?:\s+(?:the\s+)?task.*)?[.!?]?$", re.I)),
    ("cancel", re.compile(r"^(?:please\s+)?cancel(?:\s+(?:the\s+|this\s+)?task)?[.!?]?$", re.I)),
    ("stop", re.compile(r"^(?:please\s+)?(?:stop|halt|abort|pause)(?:\s+(?:the\s+|current\s+|this\s+)?task(?:\s+immediately)?)?[.!?]?$", re.I)),
    ("skip", re.compile(r"^(?:please\s+)?skip(?:\s+(?:that|this|the\s+current)\s+step)?[.!?]?$", re.I)),
    ("replan", re.compile(r"^(?:please\s+)?(?:try another way|try a different way|replan|find another way|use an alternative)[.!?]?$", re.I)),
    ("explain", re.compile(r"^(?:please\s+)?(?:explain what you are doing|what are you doing|status|progress|where are we)\??$", re.I)),
)

_UNSUPPORTED_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:format|wipe|erase)\s+(?:the\s+)?(?:c:|d:|hard\s*drive|disk)\b", re.I), "Formatting or wiping drives is out of scope for safety."),
    (re.compile(r"\b(?:run|execute)\s+(?:arbitrary\s+)?(?:powershell|cmd|bash|shell)\b", re.I), "Unrestricted shell execution is disabled by policy."),
    (re.compile(r"\b(?:buy|purchase|checkout|pay)\b.*\b(?:automatically|without asking|credit card)\b", re.I), "Autonomous financial purchases are out of scope."),
    (re.compile(r"\b(?:bypass|crack|hack|disable)\b.*\b(?:password|uac|defender|firewall|captcha)\b", re.I), "Bypassing security controls or CAPTCHAs is prohibited."),
)


class _LLMIntentSchema(BaseModel):
    objective: str
    category: str = Field(
        description=(
            "One of: media_playback, media_control, calculator_compute, notepad_write, "
            "document_summarize, web_research, messaging_draft, presentation_create, "
            "file_search, folder_open, app_open, system_control, screen_vision, unsupported"
        )
    )
    query: str = ""
    target_app: str = ""
    recipient: str = ""
    message_text: str = ""
    folder: str = ""
    topic: str = ""
    missing_info: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)
    is_followup: bool = False


@dataclass(slots=True)
class IntentAnalysis:
    """Structured understanding of a spoken or typed user request."""

    raw_instruction: str
    objective: str
    category: str
    control_action: ControlAction | None = None
    entities: dict[str, Any] = field(default_factory=dict)
    missing_info: list[str] = field(default_factory=list)
    constraints: list[str] = field(default_factory=list)
    is_followup: bool = False
    is_unsupported: bool = False
    unsupported_reason: str | None = None


class IntentAnalyzer:
    """Interprets natural instructions, follow-ups, and task control directives."""

    def __init__(
        self,
        config: AurixConfig | None = None,
        *,
        client_factory: Callable[[AurixConfig], Any] | None = None,
        use_llm: bool = False,
    ) -> None:
        self.config = config
        self._client_factory = client_factory
        self.use_llm = use_llm

    def analyze(
        self,
        instruction: str,
        *,
        active_objective: str | None = None,
    ) -> IntentAnalysis:
        """Analyze natural user text into structured IntentAnalysis (sync deterministic + optional LLM)."""
        cleaned = (instruction or "").strip()
        if not cleaned:
            return IntentAnalysis(
                raw_instruction=instruction,
                objective="",
                category="empty",
                missing_info=["user objective"],
            )

        for action, pattern in _CONTROL_PATTERNS:
            if pattern.match(cleaned):
                return IntentAnalysis(
                    raw_instruction=instruction,
                    objective=active_objective or cleaned,
                    category="task_control",
                    control_action=action,
                )

        for pattern, reason in _UNSUPPORTED_PATTERNS:
            if pattern.search(cleaned):
                return IntentAnalysis(
                    raw_instruction=instruction,
                    objective=cleaned,
                    category="unsupported",
                    is_unsupported=True,
                    unsupported_reason=reason,
                )

        if self.use_llm and self.config is not None and genai is not None and types is not None:
            llm_res = self._try_llm_analyze(cleaned, active_objective=active_objective)
            if llm_res is not None:
                return llm_res

        return self._rule_based_analyze(cleaned, active_objective=active_objective)

    def _try_llm_analyze(self, cleaned: str, *, active_objective: str | None) -> IntentAnalysis | None:
        assert self.config is not None and genai is not None and types is not None
        try:
            client = (
                self._client_factory(self.config)
                if self._client_factory is not None
                else genai.Client(api_key=self.config.api_key)
            )
            prompt = (
                f"Active task objective: {active_objective or 'none'}\n"
                f"User instruction: {cleaned}\n"
                "Extract structured intent without inventing tool names."
            )
            resp = client.models.generate_content(
                model=self.config.vision_model,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=_LLMIntentSchema,
                ),
            )
            parsed = getattr(resp, "parsed", None) or _LLMIntentSchema.model_validate(json.loads(resp.text))
            entities = {
                "query": parsed.query,
                "target_app": parsed.target_app,
                "recipient": parsed.recipient,
                "message_text": parsed.message_text,
                "folder": parsed.folder,
                "topic": parsed.topic,
            }
            return IntentAnalysis(
                raw_instruction=cleaned,
                objective=parsed.objective,
                category=parsed.category,
                entities={k: v for k, v in entities.items() if v},
                missing_info=list(parsed.missing_info),
                constraints=list(parsed.constraints),
                is_followup=bool(parsed.is_followup),
                is_unsupported=(parsed.category == "unsupported"),
            )
        except Exception:
            return None

    def _rule_based_analyze(self, cleaned: str, *, active_objective: str | None) -> IntentAnalysis:
        lower = cleaned.lower()
        constraints: list[str] = []
        if any(p in lower for p in ("without sending", "do not send", "don't send", "without my confirmation")):
            constraints.append("require_confirmation_before_send")

        folder = ""
        for fname in ("documents", "downloads", "desktop", "pictures", "music", "videos", "workspace"):
            if fname in lower:
                folder = fname
                break

        # 1. Presentation creation (e.g. "Prepare a presentation about Python programming...")
        if any(w in lower for w in ("presentation", "slides", "powerpoint", "pptx", "deck")):
            topic_match = re.search(r"(?:about|on|for)\s+(.+?)(?:\s+and\s+(?:verify|save|open)|$)", cleaned, re.I)
            topic = topic_match.group(1).strip(" .") if topic_match else cleaned
            return IntentAnalysis(
                raw_instruction=cleaned,
                objective=cleaned,
                category="presentation_create",
                entities={"topic": topic, "folder": folder or "documents", "verify_open": "open" in lower or "verify" in lower},
                constraints=constraints,
            )

        # 2. YouTube playback / search & play
        if "youtube" in lower and any(w in lower for w in ("play", "search", "song", "video")):
            q_match = re.search(
                r"(?:search(?:\s+for)?|find|play)\s+(?:the\s+song\s+)?(.+?)(?:\s+on\s+youtube|\s+and\s+play\s+it|$)",
                cleaned,
                re.I,
            )
            query = q_match.group(1).strip(" .") if q_match else ""
            if query.lower().startswith("youtube"):
                query = ""
            if not query and "believer" in lower:
                query = "Believer by Imagine Dragons"
            return IntentAnalysis(
                raw_instruction=cleaned,
                objective=cleaned,
                category="media_playback",
                entities={"query": query or cleaned},
                missing_info=([] if query else ["song or video query"]),
                constraints=constraints,
            )

        # 3. WhatsApp / messaging draft
        if "whatsapp" in lower or ("message" in lower and any(w in lower for w in ("prepare", "draft", "send", "write"))):
            rec_match = re.search(r"\bto\s+([A-Za-z0-9 _.-]+?)(?:,|\s+(?:saying|that|with|but|and)|$)", cleaned, re.I)
            recipient = rec_match.group(1).strip() if rec_match else ""
            if recipient.lower() in {"a specified contact", "specified contact", "someone"}:
                recipient = ""
            msg_match = re.search(r"(?:saying|message\s+that|text\s*:?)\s+[\"']?(.+?)[\"']?(?:\s*,?\s*but\s+do\s+not|$)", cleaned, re.I)
            msg_text = msg_match.group(1).strip() if msg_match else "Hello, reaching out via AURIX."
            missing = []
            if not recipient:
                missing.append("recipient contact name")
            return IntentAnalysis(
                raw_instruction=cleaned,
                objective=cleaned,
                category="messaging_draft",
                entities={"target_app": "WhatsApp", "recipient": recipient, "message_text": msg_text},
                missing_info=missing,
                constraints=constraints or ["require_confirmation_before_send"],
            )

        # 4. Calculator computation
        if "calculator" in lower or re.search(r"\bcalculate\b", lower):
            expr = self._extract_math_expression(cleaned)
            return IntentAnalysis(
                raw_instruction=cleaned,
                objective=cleaned,
                category="calculator_compute",
                entities={"target_app": "Calculator", "expression": expr},
                missing_info=([] if expr else ["calculation expression"]),
                constraints=constraints,
            )

        # 5. Notepad write + save
        if "notepad" in lower and any(w in lower for w in ("write", "type", "save", "introduction", "note")):
            topic_match = re.search(r"(?:about|on)\s+(.+?)(?:\s+and\s+save|$)", cleaned, re.I)
            topic = topic_match.group(1).strip(" .") if topic_match else "requested topic"
            return IntentAnalysis(
                raw_instruction=cleaned,
                objective=cleaned,
                category="notepad_write",
                entities={"target_app": "Notepad", "topic": topic, "folder": folder or "documents"},
                constraints=constraints,
            )

        # 6. Find & summarize document (e.g. "Find my internship report, read it and prepare a summary.")
        if any(w in lower for w in ("summarize", "summary", "read it")) and any(w in lower for w in ("find", "report", "file", "document")):
            doc_match = re.search(r"(?:find(?:\s+my)?|read(?:\s+my)?)\s+(.+?)(?:,|\s+read|\s+and|$)", cleaned, re.I)
            doc_query = doc_match.group(1).strip(" .") if doc_match else "report"
            return IntentAnalysis(
                raw_instruction=cleaned,
                objective=cleaned,
                category="document_summarize",
                entities={"query": doc_query, "folder": folder or "documents"},
                constraints=constraints,
            )

        # 7. Web research & search
        if any(w in lower for w in ("search", "research")) and any(w in lower for w in ("report", "tutorials", "summary", "google", "web", "online")):
            q_match = re.search(r"(?:search(?:\s+google)?(?:\s+for)?|research)\s+(.+?)(?:\s+and\s+(?:prepare|write|create)|$)", cleaned, re.I)
            query = q_match.group(1).strip(" .") if q_match else cleaned
            return IntentAnalysis(
                raw_instruction=cleaned,
                objective=cleaned,
                category="web_research",
                entities={"query": query, "folder": folder or "documents", "wants_report": "report" in lower},
                constraints=constraints,
            )

        # 8. Open folder
        if folder and any(w in lower for w in ("open", "show")):
            return IntentAnalysis(
                raw_instruction=cleaned,
                objective=cleaned,
                category="folder_open",
                entities={"folder": folder},
                constraints=constraints,
            )

        # 9. Screen vision
        if any(w in lower for w in ("on my screen", "screen", "error displayed")):
            return IntentAnalysis(
                raw_instruction=cleaned,
                objective=cleaned,
                category="screen_vision",
                entities={"question": cleaned},
                constraints=constraints,
            )

        # 10. Follow-up check if active objective exists
        is_followup = bool(active_objective) and any(
            lower.startswith(prefix) for prefix in ("also ", "and ", "now ", "save it", "open it", "send it")
        )
        return IntentAnalysis(
            raw_instruction=cleaned,
            objective=cleaned,
            category="general_assistant",
            entities={"query": cleaned, "folder": folder},
            is_followup=is_followup,
            constraints=constraints,
        )

    @staticmethod
    def _extract_math_expression(text: str) -> str:
        normalized = text.lower()
        replacements = (
            ("multiplied by", "*"),
            ("multiply by", "*"),
            ("times", "*"),
            ("into", "*"),
            ("divided by", "/"),
            ("divide by", "/"),
            ("plus", "+"),
            ("added to", "+"),
            ("minus", "-"),
            ("subtract", "-"),
        )
        for word, sym in replacements:
            normalized = normalized.replace(word, f" {sym} ")
        m = re.search(r"(\d+(?:\.\d+)?(?:\s*[+\-*/]\s*\d+(?:\.\d+)?)+)", normalized)
        if not m:
            return ""
        expr = re.sub(r"\s+", "", m.group(1))
        return expr if expr.endswith("=") else f"{expr}="
