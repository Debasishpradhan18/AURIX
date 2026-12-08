"""Intelligent memory extraction distinguishing durable preferences, explicit requests, temporary chatter, assumptions, and sensitive facts."""

from __future__ import annotations

import re

from aurix.memory.models import ExtractionCandidate
from aurix.security import redact_secrets


_SECRET_OR_CREDENTIAL_RE = re.compile(
    r"(?i)\b(password|passcode|pin\s+number|api[\s_-]?key|secret[\s_-]?key|access[\s_-]?token|"
    r"otp|cvv|credit\s+card|debit\s+card|ssn|social\s+security|bank\s+account)\b|"
    r"\bAIza[0-9A-Za-z_-]{15,}\b|\bsk-[0-9A-Za-z]{16,}\b"
)
_SENSITIVE_PERSONAL_RE = re.compile(
    r"(?i)\b(phone\s+number|mobile\s+number|home\s+address|street\s+address|salary|"
    r"medical|diagnosis|passport|aadhaar|pan\s+card|date\s+of\s+birth|birthday\s+is)\b"
)
_ASSUMPTION_RE = re.compile(
    r"(?i)\b(i\s+think|maybe|perhaps|probably|might\s+be|could\s+be|i\s+guess|"
    r"presumably|possibly|seems\s+like|not\s+sure)\b"
)
_TEMPORARY_RE = re.compile(
    r"(?i)\b(right\s+now|at\s+the\s+moment|temporarily|just\s+for\s+now|today\s+only|"
    r"this\s+once|currently\s+looking)\b"
)
_EXPLICIT_REMEMBER_RE = re.compile(
    r"(?i)^(?:please\s+)?(?:remember(?:\s+that)?|save(?:\s+that|\s+this)?|"
    r"note(?:\s+that)?|keep\s+in\s+mind(?:\s+that)?|store(?:\s+that)?)\s+(.+)$"
)
_BROWSER_PREF_RE = re.compile(
    r"(?i)\b(?:prefer|use|favorite|default|open\s+links\s+with)\s+(brave|chrome|google\s+chrome|edge|microsoft\s+edge|firefox)\b"
)
_LANGUAGE_PREF_RE = re.compile(
    r"(?i)\b(?:my\s+preferred\s+language\s+is|speak\s+in|reply\s+in|prefer)\s+(english|hindi|spanish|french|german|japanese)\b"
)
_PROJECT_DIR_RE = re.compile(
    r"(?i)\b(?:project\s+(?:folder|directory|path)|workspace\s+(?:folder|directory|path)|work\s+in)\s+(?:is\s+)?([A-Za-z]:\\[^\n,;]+|Documents|Desktop|Downloads)"
)
_PROJECT_NAME_RE = re.compile(
    r"(?i)\b(?:my\s+(?:current\s+)?project\s+is|working\s+on\s+(?:a\s+)?project\s+(?:called|named)?)\s+([A-Za-z0-9_.-]{2,40})"
)
_PREFERRED_APP_RE = re.compile(
    r"(?i)\bmy\s+preferred\s+([a-z0-9_ ]{2,24})\s+(?:app|application|tool|editor)\s+is\s+([A-Za-z0-9_. -]{2,40})"
)
_PREFER_GENERIC_RE = re.compile(
    r"(?i)\b(?:i\s+prefer|i\s+always\s+use|my\s+preference\s+is|save\s+my\s+notes\s+in)\s+(.+)$"
)


def contains_secret_pattern(text: str) -> bool:
    """Return True if text looks like a password, API key, OTP, or financial credential."""
    return bool(_SECRET_OR_CREDENTIAL_RE.search(text))


class MemoryExtractor:
    """Classifies user statements and optional explicit memories safely."""

    def __init__(self, *, secrets_to_redact: tuple[str, ...] = ()) -> None:
        self.secrets_to_redact = secrets_to_redact

    def classify_text(
        self,
        text: str,
        *,
        explicit_category: str | None = None,
        source: str = "user_explicit",
        confirmed: bool = False,
    ) -> ExtractionCandidate:
        """Classify a piece of information before persistence."""
        cleaned = redact_secrets(" ".join(text.strip().split()), self.secrets_to_redact)
        if not cleaned:
            return ExtractionCandidate(
                classification="temporary_context",
                category="general",
                content="",
                should_persist=False,
                reason="Empty content.",
            )

        # Rule 1: Never store API keys, passwords, OTPs, or financial credentials
        if contains_secret_pattern(cleaned):
            return ExtractionCandidate(
                classification="sensitive_personal",
                category="personal_fact",
                content="[REDACTED_CREDENTIAL]",
                confidence=1.0,
                sensitivity="sensitive",
                retention_policy="session",
                should_persist=False,
                requires_confirmation=True,
                reason="Credentials, passwords, OTPs, and secret keys cannot be persisted in long-term memory.",
            )

        # Rule 2: Never turn AI assumptions or speculative statements into confirmed facts
        if source in {"ai_inference", "assistant_guess"} or _ASSUMPTION_RE.search(cleaned):
            return ExtractionCandidate(
                classification="unverified_assumption",
                category=explicit_category or "general",
                content=cleaned,
                confidence=0.35,
                sensitivity="internal",
                retention_policy="session",
                should_persist=False,
                requires_confirmation=False,
                reason="Unverified assumption or speculative statement; not persisted as a confirmed fact.",
            )

        # Rule 3: Sensitive personal data requires explicit confirmation
        if _SENSITIVE_PERSONAL_RE.search(cleaned):
            return ExtractionCandidate(
                classification="sensitive_personal",
                category=explicit_category or "personal_fact",
                content=cleaned,
                confidence=0.95 if confirmed else 0.75,
                sensitivity="sensitive",
                retention_policy="long_term",
                should_persist=bool(confirmed),
                requires_confirmation=not confirmed,
                reason="Sensitive personal information requires explicit user confirmation before storage.",
            )

        # Rule 4: Temporary context stays in short-term session memory only
        if _TEMPORARY_RE.search(cleaned) and not explicit_category and not _EXPLICIT_REMEMBER_RE.match(cleaned):
            return ExtractionCandidate(
                classification="temporary_context",
                category="general",
                content=cleaned,
                confidence=0.6,
                sensitivity="public",
                retention_policy="session",
                should_persist=False,
                reason="Temporary conversational context belongs in short-term memory only.",
            )

        # Strip leading "remember that..." prefix if explicit
        explicit_match = _EXPLICIT_REMEMBER_RE.match(cleaned)
        body = explicit_match.group(1).strip() if explicit_match else cleaned

        # Rule 5: Structured preference extraction & conflict key derivation
        browser_match = _BROWSER_PREF_RE.search(body)
        if browser_match:
            browser_name = browser_match.group(1).lower().replace("google ", "").replace("microsoft ", "")
            return ExtractionCandidate(
                classification="stable_preference",
                category="preferred_app",
                content=f"Preferred browser is {browser_name.title()}",
                key="preferred_browser",
                confidence=0.98,
                sensitivity="internal",
                retention_policy="permanent",
                should_persist=True,
                reason="Detected durable browser preference.",
            )

        lang_match = _LANGUAGE_PREF_RE.search(body)
        if lang_match:
            lang = lang_match.group(1).title()
            return ExtractionCandidate(
                classification="stable_preference",
                category="language",
                content=f"Preferred language is {lang}",
                key="preferred_language",
                confidence=0.98,
                sensitivity="internal",
                retention_policy="permanent",
                should_persist=True,
                reason="Detected durable language preference.",
            )

        dir_match = _PROJECT_DIR_RE.search(body)
        if dir_match:
            folder = dir_match.group(1).strip()
            return ExtractionCandidate(
                classification="stable_preference",
                category="authorized_directory",
                content=f"Authorized project directory: {folder}",
                key="authorized_project_directory",
                confidence=0.95,
                sensitivity="internal",
                retention_policy="permanent",
                should_persist=True,
                reason="Detected project or workspace directory preference.",
            )

        app_match = _PREFERRED_APP_RE.search(body)
        if app_match:
            domain = re.sub(r"\s+", "_", app_match.group(1).strip().lower())
            app_name = app_match.group(2).strip()
            return ExtractionCandidate(
                classification="stable_preference",
                category="preferred_app",
                content=f"Preferred {app_match.group(1).strip()} application is {app_name}",
                key=f"preferred_app:{domain}",
                confidence=0.96,
                sensitivity="internal",
                retention_policy="permanent",
                should_persist=True,
                reason="Detected durable application preference.",
            )

        proj_match = _PROJECT_NAME_RE.search(body)
        if proj_match:
            proj_name = proj_match.group(1).strip()
            return ExtractionCandidate(
                classification="stable_preference",
                category="project",
                content=f"Active user project: {proj_name}",
                key=f"project:{proj_name.lower()}",
                confidence=0.9,
                sensitivity="internal",
                retention_policy="long_term",
                should_persist=True,
                reason="Detected project name.",
            )

        if explicit_match or explicit_category:
            category = explicit_category or "preference"
            if category == "preference" and re.search(r"(?i)\bdocuments|desktop|downloads|folder|directory\b", body):
                key = "preferred_save_location"
            else:
                key = None
            return ExtractionCandidate(
                classification="explicit_request",
                category=category,
                content=body,
                key=key,
                confidence=0.98,
                sensitivity="internal",
                retention_policy="long_term",
                should_persist=True,
                reason="Explicit user memory request.",
            )

        if _PREFER_GENERIC_RE.search(body):
            return ExtractionCandidate(
                classification="stable_preference",
                category="preference",
                content=body,
                key="preferred_save_location" if "save" in body.lower() else None,
                confidence=0.9,
                sensitivity="internal",
                retention_policy="long_term",
                should_persist=True,
                reason="Detected stable user preference.",
            )

        # Default conversational chatter: keep short-term only
        return ExtractionCandidate(
            classification="temporary_context",
            category="general",
            content=body,
            confidence=0.5,
            sensitivity="public",
            retention_policy="session",
            should_persist=False,
            reason="Ordinary conversation turn; do not persist permanently by default.",
        )
