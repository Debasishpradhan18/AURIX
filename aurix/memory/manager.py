"""Centralized MemoryManager coordinating short-term, persistent SQLite, episodic, semantic, and procedural memory."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Sequence
import uuid

from aurix.memory.extractor import MemoryExtractor, contains_secret_pattern
from aurix.memory.models import (
    AccessScope,
    EpisodicRecord,
    EpisodeType,
    MemoryRecord,
    MemorySearchHit,
    ProceduralRecord,
    RetentionPolicy,
    SensitivityLevel,
    compute_expiry_iso,
    utc_now_iso,
)
from aurix.memory.semantic import SemanticMemoryRetriever, text_similarity
from aurix.memory.store import SQLiteMemoryStore
from aurix.security import redact_secrets


class MemoryManager:
    """Thread-safe, privacy-first coordinator for AURIX M6 long-term intelligence."""

    def __init__(
        self,
        db_path: str | Path,
        *,
        secrets_to_redact: tuple[str, ...] = (),
        max_recall: int = 8,
        embedder: Callable[[str], Sequence[float]] | None = None,
    ) -> None:
        self.db_path = Path(db_path)
        self.secrets_to_redact = secrets_to_redact
        self.max_recall = max(1, min(int(max_recall), 20))
        self.store = SQLiteMemoryStore(self.db_path)
        self.retriever = SemanticMemoryRetriever(self.store, embedder=embedder)
        self.extractor = MemoryExtractor(secrets_to_redact=secrets_to_redact)

    def close(self) -> None:
        """Close the underlying SQLite connection cleanly."""
        self.store.close()

    # ------------------------------------------------------------------
    # Long-term Persistent Memory Operations
    # ------------------------------------------------------------------

    def remember(
        self,
        content: str,
        *,
        category: str | None = None,
        source: str = "user_explicit",
        key: str | None = None,
        confidence: float | None = None,
        sensitivity: SensitivityLevel | None = None,
        retention_policy: RetentionPolicy | None = None,
        access_scope: AccessScope = "agent_readable",
        confirmed: bool = False,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Store or update an authorized persistent memory with dedupe, conflict handling, and privacy checks."""
        scrubbed = redact_secrets(" ".join(content.strip().split()), self.secrets_to_redact)
        if not scrubbed:
            return {
                "ok": False,
                "action": "rejected",
                "error_code": "MEMORY_EMPTY",
                "message": "Memory content cannot be empty.",
            }

        if contains_secret_pattern(scrubbed):
            return {
                "ok": False,
                "action": "rejected",
                "error_code": "MEMORY_SECRET_BLOCKED",
                "message": "Credentials, passwords, API keys, OTPs, and payment numbers are never stored in memory.",
            }

        extracted = self.extractor.classify_text(
            scrubbed,
            explicit_category=category,
            source=source,
            confirmed=confirmed,
        )

        if extracted.classification == "unverified_assumption":
            return {
                "ok": False,
                "action": "rejected",
                "error_code": "UNVERIFIED_ASSUMPTION_REJECTED",
                "message": "Unverified assumptions or guesses cannot be stored as confirmed user facts.",
            }

        if extracted.requires_confirmation and not confirmed:
            return {
                "ok": False,
                "action": "approval_required",
                "approval_required": True,
                "error_code": "MEMORY_CONFIRMATION_REQUIRED",
                "message": (
                    f"This looks like sensitive personal information ({extracted.category}). "
                    "Please confirm explicitly before I save it."
                ),
            }

        final_category = category or extracted.category
        final_key = key or extracted.key
        final_content = extracted.content
        final_conf = float(confidence if confidence is not None else extracted.confidence)
        final_conf = max(0.05, min(1.0, final_conf))
        final_sensitivity: SensitivityLevel = sensitivity or extracted.sensitivity
        final_retention: RetentionPolicy = retention_policy or extracted.retention_policy
        now_iso = utc_now_iso()
        expires_at = compute_expiry_iso(final_retention)

        # 1. Conflict handling by logical key (e.g., preferred_browser: Chrome -> Brave)
        if final_key:
            existing_by_key = self.store.get_memory_by_key(final_key, category=final_category)
            if existing_by_key is None:
                existing_by_key = self.store.get_memory_by_key(final_key)
            if existing_by_key is not None:
                if existing_by_key.content.strip().lower() == final_content.strip().lower():
                    existing_by_key.updated_at = now_iso
                    existing_by_key.confidence = max(existing_by_key.confidence, final_conf)
                    self.store.upsert_memory(existing_by_key)
                    return {
                        "ok": True,
                        "action": "deduplicated",
                        "memory": existing_by_key.to_dict(),
                        "message": f"Already remembered: {existing_by_key.content}",
                    }
                updated_meta = dict(existing_by_key.metadata)
                history = list(updated_meta.get("previous_values", []))
                history.append({"content": existing_by_key.content, "replaced_at": now_iso})
                updated_meta["previous_values"] = history[-5:]
                if metadata:
                    updated_meta.update(metadata)
                existing_by_key.category = final_category
                existing_by_key.content = final_content
                existing_by_key.source = source
                existing_by_key.updated_at = now_iso
                existing_by_key.confidence = final_conf
                existing_by_key.sensitivity = final_sensitivity
                existing_by_key.retention_policy = final_retention
                existing_by_key.access_scope = access_scope
                existing_by_key.expires_at = expires_at
                existing_by_key.metadata = updated_meta
                self.store.upsert_memory(existing_by_key)
                return {
                    "ok": True,
                    "action": "conflict_updated",
                    "memory": existing_by_key.to_dict(),
                    "message": f"Updated preference for {final_key}: {final_content}",
                }

        # 2. Near-duplicate detection within the same category
        existing_candidates = self.store.list_memories(category=final_category, limit=100)
        for existing in existing_candidates:
            if text_similarity(existing.content, final_content) >= 0.88:
                existing.updated_at = now_iso
                existing.confidence = max(existing.confidence, final_conf)
                self.store.upsert_memory(existing)
                return {
                    "ok": True,
                    "action": "deduplicated",
                    "memory": existing.to_dict(),
                    "message": f"Refreshed existing memory: {existing.content}",
                }

        # 3. Create new record
        record = MemoryRecord(
            memory_id=f"mem-{uuid.uuid4().hex[:10]}",
            category=final_category,
            content=final_content,
            source=source,
            created_at=now_iso,
            updated_at=now_iso,
            confidence=final_conf,
            sensitivity=final_sensitivity,
            retention_policy=final_retention,
            access_scope=access_scope,
            key=final_key,
            expires_at=expires_at,
            metadata=dict(metadata or {}),
        )
        self.store.upsert_memory(record)
        return {
            "ok": True,
            "action": "created",
            "memory": record.to_dict(),
            "message": f"Remembered ({final_category}): {final_content}",
        }

    def process_conversation_statement(
        self,
        text: str,
        *,
        source: str = "user_utterance",
        confirmed: bool = False,
    ) -> dict[str, Any]:
        """Selectively evaluate an ordinary conversation utterance; only persist explicit or stable preferences."""
        candidate = self.extractor.classify_text(text, source=source, confirmed=confirmed)
        if not candidate.should_persist:
            return {
                "ok": False,
                "action": "skipped",
                "classification": candidate.classification,
                "approval_required": candidate.requires_confirmation,
                "reason": candidate.reason,
            }
        return self.remember(
            candidate.content,
            category=candidate.category,
            source=source,
            key=candidate.key,
            confidence=candidate.confidence,
            sensitivity=candidate.sensitivity,
            retention_policy=candidate.retention_policy,
            confirmed=confirmed,
        )

    def recall(
        self,
        query: str,
        *,
        category: str | None = None,
        limit: int | None = None,
        include_episodes: bool = True,
        include_procedures: bool = True,
    ) -> list[MemorySearchHit]:
        """Retrieve bounded, relevant memories via FTS5 + semantic similarity + recency."""
        self.store.purge_expired()
        bounded = max(1, min(int(limit or self.max_recall), 20))
        return self.retriever.search(
            query,
            limit=bounded,
            category=category,
            include_episodes=include_episodes,
            include_procedures=include_procedures,
        )

    def update_memory(
        self,
        memory_id_or_query: str,
        new_content: str,
        *,
        category: str | None = None,
        confirmed: bool = False,
    ) -> dict[str, Any]:
        """Update an existing memory record by ID or highest-confidence search match."""
        scrubbed = redact_secrets(" ".join(new_content.strip().split()), self.secrets_to_redact)
        if not scrubbed:
            return {"ok": False, "error_code": "MEMORY_EMPTY", "message": "New content cannot be empty."}
        if contains_secret_pattern(scrubbed):
            return {
                "ok": False,
                "error_code": "MEMORY_SECRET_BLOCKED",
                "message": "Credentials or secret values cannot be saved in memory.",
            }

        target = self.store.get_memory(memory_id_or_query)
        if target is None:
            target = self.store.get_memory_by_key(memory_id_or_query, category=category)
        if target is None:
            hits = self.recall(
                memory_id_or_query,
                category=category,
                limit=3,
                include_episodes=False,
                include_procedures=False,
            )
            if hits and hits[0].score >= 0.30 and isinstance(hits[0].record, MemoryRecord):
                target = hits[0].record

        if target is None:
            return {
                "ok": False,
                "error_code": "MEMORY_NOT_FOUND",
                "message": f"No matching memory found for '{memory_id_or_query}'.",
            }

        extracted = self.extractor.classify_text(
            scrubbed,
            explicit_category=category or target.category,
            source="user_update",
            confirmed=confirmed,
        )
        if extracted.requires_confirmation and not confirmed:
            return {
                "ok": False,
                "approval_required": True,
                "error_code": "MEMORY_CONFIRMATION_REQUIRED",
                "message": "Sensitive update requires explicit user confirmation.",
            }

        now_iso = utc_now_iso()
        history = list(target.metadata.get("previous_values", []))
        history.append({"content": target.content, "replaced_at": now_iso})
        target.metadata["previous_values"] = history[-5:]
        target.content = extracted.content
        if category:
            target.category = category
        target.updated_at = now_iso
        target.source = "user_update"
        self.store.upsert_memory(target)
        return {
            "ok": True,
            "action": "updated",
            "memory": target.to_dict(),
            "message": f"Updated memory {target.memory_id}: {target.content}",
        }

    def forget(
        self,
        *,
        memory_id: str | None = None,
        query: str | None = None,
        category: str | None = None,
        clear_all: bool = False,
        confirmed: bool = False,
    ) -> dict[str, Any]:
        """Delete a single memory by ID/query or clear all memories with explicit confirmation."""
        if clear_all:
            if not confirmed:
                return {
                    "ok": False,
                    "approval_required": True,
                    "error_code": "MEMORY_CLEAR_CONFIRMATION_REQUIRED",
                    "message": "Clearing all persistent memories requires explicit confirmation.",
                }
            mem_count = self.store.clear_memories()
            ep_count = self.store.clear_episodes()
            return {
                "ok": True,
                "action": "cleared_all",
                "deleted_memories": mem_count,
                "deleted_episodes": ep_count,
                "message": f"Deleted {mem_count} long-term memories and {ep_count} episodic records.",
            }

        if memory_id:
            if self.store.delete_memory(memory_id):
                return {
                    "ok": True,
                    "action": "deleted",
                    "memory_id": memory_id,
                    "message": f"Forgot memory {memory_id}.",
                }
            if self.store.delete_episode(memory_id):
                return {
                    "ok": True,
                    "action": "deleted",
                    "episode_id": memory_id,
                    "message": f"Forgot episode {memory_id}.",
                }
            return {
                "ok": False,
                "error_code": "MEMORY_NOT_FOUND",
                "message": f"No memory found with ID '{memory_id}'.",
            }

        if query:
            hits = self.recall(
                query,
                category=category,
                limit=3,
                include_episodes=False,
                include_procedures=False,
            )
            if not hits:
                return {
                    "ok": False,
                    "error_code": "MEMORY_NOT_FOUND",
                    "message": f"No memory matched '{query}'.",
                }
            best = hits[0]
            self.store.delete_memory(best.record_id)
            return {
                "ok": True,
                "action": "deleted",
                "memory_id": best.record_id,
                "deleted_content": best.content,
                "message": f"Forgot: {best.content}",
            }

        return {
            "ok": False,
            "error_code": "INVALID_FORGET_REQUEST",
            "message": "Specify a memory_id, query, or clear_all=True.",
        }

    def list_memories(self, *, category: str | None = None, limit: int = 20) -> list[MemoryRecord]:
        self.store.purge_expired()
        return self.store.list_memories(category=category, limit=max(1, min(limit, 100)))

    def get_user_preferences(self) -> dict[str, Any]:
        """Return structured user preferences aggregated from long-term memory."""
        self.store.purge_expired()
        records = self.store.list_memories(limit=150)
        prefs: dict[str, Any] = {
            "preferred_browser": None,
            "preferred_language": None,
            "preferred_save_location": None,
            "authorized_project_directory": None,
            "preferred_apps": {},
            "frequent_tools": [],
            "projects": [],
            "other_preferences": [],
        }
        for rec in records:
            if rec.key == "preferred_browser" and not prefs["preferred_browser"]:
                prefs["preferred_browser"] = rec.content.replace("Preferred browser is ", "").strip()
            elif rec.key == "preferred_language" and not prefs["preferred_language"]:
                prefs["preferred_language"] = rec.content.replace("Preferred language is ", "").strip()
            elif rec.key == "preferred_save_location" and not prefs["preferred_save_location"]:
                prefs["preferred_save_location"] = rec.content
            elif rec.key == "authorized_project_directory" and not prefs["authorized_project_directory"]:
                prefs["authorized_project_directory"] = rec.content.replace("Authorized project directory: ", "").strip()
            elif rec.category == "preferred_app":
                prefs["preferred_apps"][rec.key or rec.memory_id] = rec.content
            elif rec.category == "frequent_tool":
                prefs["frequent_tools"].append(rec.content)
            elif rec.category == "project":
                prefs["projects"].append(rec.content)
            elif rec.category == "preference":
                prefs["other_preferences"].append(rec.content)
        return prefs

    # ------------------------------------------------------------------
    # Episodic Memory Operations
    # ------------------------------------------------------------------

    def record_episode(
        self,
        *,
        episode_type: EpisodeType,
        title: str,
        summary: str,
        project_name: str | None = None,
        objective: str | None = None,
        outcome_status: str = "completed",
        decisions: list[str] | None = None,
        errors: list[str] | None = None,
        artifact_paths: list[str] | None = None,
        unfinished_steps: list[str] | None = None,
        source: str = "orchestrator",
        created_at: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> EpisodicRecord:
        """Persist an authorized episodic record with secret scrubbing."""
        now_iso = created_at or utc_now_iso()
        if created_at:
            try:
                parsed = datetime.fromisoformat(created_at)
                if parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                now_iso = parsed.astimezone(timezone.utc).isoformat()
            except ValueError:
                now_iso = created_at
        ep = EpisodicRecord(
            episode_id=f"ep-{uuid.uuid4().hex[:10]}",
            episode_type=episode_type,
            title=redact_secrets(title[:160], self.secrets_to_redact),
            summary=redact_secrets(summary[:1000], self.secrets_to_redact),
            created_at=now_iso,
            updated_at=now_iso,
            project_name=project_name,
            objective=redact_secrets(objective[:300], self.secrets_to_redact) if objective else None,
            outcome_status=outcome_status,
            decisions=[redact_secrets(d, self.secrets_to_redact) for d in (decisions or [])],
            errors=[redact_secrets(e, self.secrets_to_redact) for e in (errors or [])],
            artifact_paths=list(artifact_paths or []),
            unfinished_steps=list(unfinished_steps or []),
            source=source,
            metadata={**(metadata or {}), "auto_resume_allowed": False},
        )
        return self.store.add_episode(ep)

    def get_task_history(
        self,
        *,
        query: str | None = None,
        timeframe: str | None = None,
        project_name: str | None = None,
        limit: int = 10,
        now: datetime | None = None,
    ) -> list[EpisodicRecord]:
        """Retrieve episodic task/project/session history across local calendar timeframes."""
        ref = now if now is not None else datetime.now().astimezone()
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=datetime.now().astimezone().tzinfo or timezone.utc)
        start_iso: str | None = None
        end_iso: str | None = None

        tf = (timeframe or "").strip().lower()
        if tf in {"today", "completed today"}:
            start_dt = ref.replace(hour=0, minute=0, second=0, microsecond=0)
            start_iso = start_dt.astimezone(timezone.utc).isoformat()
        elif tf == "yesterday":
            today_start = ref.replace(hour=0, minute=0, second=0, microsecond=0)
            start_iso = (today_start - timedelta(days=1)).astimezone(timezone.utc).isoformat()
            end_iso = today_start.astimezone(timezone.utc).isoformat()
        elif tf in {"week", "last_week", "this_week", "recent"}:
            start_iso = (ref - timedelta(days=7)).astimezone(timezone.utc).isoformat()

        if query and not tf and not project_name:
            fts_or_sem = self.retriever.search(
                query,
                limit=limit,
                include_episodes=True,
                include_procedures=False,
            )
            ep_hits = [
                hit.record
                for hit in fts_or_sem
                if isinstance(hit.record, EpisodicRecord)
            ]
            if ep_hits:
                return ep_hits[:limit]

        episodes = self.store.query_episodes(
            project_name=project_name,
            start_iso=start_iso,
            end_iso=end_iso,
            limit=limit,
        )
        if query and episodes:
            q_lower = query.lower()
            filtered = [
                ep
                for ep in episodes
                if q_lower in ep.title.lower()
                or q_lower in ep.summary.lower()
                or (ep.project_name and q_lower in ep.project_name.lower())
                or (ep.objective and q_lower in ep.objective.lower())
            ]
            if filtered:
                return filtered[:limit]
        return episodes[:limit]

    # ------------------------------------------------------------------
    # Procedural Memory Operations
    # ------------------------------------------------------------------

    def save_procedure(
        self,
        *,
        name: str,
        trigger_summary: str,
        steps: list[dict[str, Any]],
        source: str = "verified_execution",
        verified: bool = True,
    ) -> ProceduralRecord:
        """Persist a verified structured tool sequence (never arbitrary code)."""
        sanitized_steps: list[dict[str, Any]] = []
        required_tools: list[str] = []
        for idx, step in enumerate(steps, start=1):
            tool_name = str(step.get("tool_name", "")).strip()
            if not tool_name:
                continue
            if tool_name not in required_tools:
                required_tools.append(tool_name)
            sanitized_steps.append(
                {
                    "step_id": str(step.get("step_id") or f"step_{idx}"),
                    "description": redact_secrets(str(step.get("description", "")), self.secrets_to_redact),
                    "tool_name": tool_name,
                    "tool_args": dict(step.get("tool_args") or {}),
                    "depends_on": list(step.get("depends_on") or []),
                    "expected_outcome": redact_secrets(str(step.get("expected_outcome", "")), self.secrets_to_redact),
                }
            )

        now_iso = utc_now_iso()
        # Check for existing matching procedure to increment reuse count
        for existing in self.store.list_procedures(limit=100):
            if text_similarity(existing.trigger_summary, trigger_summary) >= 0.85 and existing.required_tools == required_tools:
                existing.success_count += 1
                existing.updated_at = now_iso
                existing.last_used_at = now_iso
                existing.verified = verified
                existing.steps = sanitized_steps
                return self.store.upsert_procedure(existing)

        proc = ProceduralRecord(
            procedure_id=f"proc-{uuid.uuid4().hex[:10]}",
            name=redact_secrets(name[:120], self.secrets_to_redact),
            trigger_summary=redact_secrets(trigger_summary[:240], self.secrets_to_redact),
            steps=sanitized_steps,
            required_tools=required_tools,
            created_at=now_iso,
            updated_at=now_iso,
            last_used_at=now_iso,
            verified=verified,
            source=source,
        )
        return self.store.upsert_procedure(proc)

    def find_matching_procedure(self, objective: str, *, min_score: float = 0.48) -> ProceduralRecord | None:
        """Find the best verified procedural memory matching an objective."""
        hits = self.retriever.search(
            objective,
            limit=3,
            include_episodes=False,
            include_procedures=True,
            min_score=min_score,
        )
        for hit in hits:
            if hit.record_type == "procedure" and isinstance(hit.record, ProceduralRecord):
                return hit.record
        return None

    # ------------------------------------------------------------------
    # Planner Integration & Async Voice-Safe Wrappers
    # ------------------------------------------------------------------

    def get_planner_context(self, objective: str) -> dict[str, Any]:
        """Build bounded memory/preference context to inform TaskPlanner before planning."""
        prefs = self.get_user_preferences()
        hits = self.recall(objective, limit=self.max_recall, include_episodes=True, include_procedures=True)
        matched_proc = self.find_matching_procedure(objective)

        return {
            "preferences": prefs,
            "preferred_browser": prefs.get("preferred_browser"),
            "preferred_language": prefs.get("preferred_language"),
            "preferred_save_location": prefs.get("preferred_save_location"),
            "authorized_project_directory": prefs.get("authorized_project_directory"),
            "relevant_memories": [
                h.to_dict() for h in hits if h.record_type == "memory"
            ][:5],
            "relevant_episodes": [
                h.to_dict() for h in hits if h.record_type == "episode"
            ][:3],
            "matched_procedure": matched_proc.to_dict() if matched_proc else None,
        }

    def record_tool_usage(self, tool_name: str) -> None:
        """Track frequently used tools lightly in persistent memory."""
        if not tool_name:
            return
        key = f"frequent_tool:{tool_name}"
        existing = self.store.get_memory_by_key(key, category="frequent_tool")
        now_iso = utc_now_iso()
        if existing is None:
            rec = MemoryRecord(
                memory_id=f"mem-{uuid.uuid4().hex[:10]}",
                category="frequent_tool",
                key=key,
                content=f"Tool {tool_name} used 1 time(s).",
                source="tool_observed",
                created_at=now_iso,
                updated_at=now_iso,
                confidence=0.8,
                sensitivity="public",
                retention_policy="long_term",
                metadata={"tool_name": tool_name, "count": 1},
            )
            self.store.upsert_memory(rec)
        else:
            count = int(existing.metadata.get("count", 1)) + 1
            existing.metadata["count"] = count
            existing.content = f"Tool {tool_name} used {count} time(s)."
            existing.updated_at = now_iso
            existing.confidence = min(1.0, 0.75 + 0.02 * count)
            self.store.upsert_memory(existing)

    # Async non-blocking wrappers for real-time voice loop
    async def remember_async(self, content: str, **kwargs: Any) -> dict[str, Any]:
        return await asyncio.to_thread(self.remember, content, **kwargs)

    async def recall_async(self, query: str, **kwargs: Any) -> list[MemorySearchHit]:
        return await asyncio.to_thread(self.recall, query, **kwargs)

    async def get_planner_context_async(self, objective: str) -> dict[str, Any]:
        return await asyncio.to_thread(self.get_planner_context, objective)

    async def record_episode_async(self, **kwargs: Any) -> EpisodicRecord:
        return await asyncio.to_thread(self.record_episode, **kwargs)
