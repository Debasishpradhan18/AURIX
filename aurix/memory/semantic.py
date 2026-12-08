"""Semantic & hybrid (FTS5 + cosine + recency + confidence) retrieval for AURIX M6."""

from __future__ import annotations

from datetime import datetime, timezone
from difflib import SequenceMatcher
import hashlib
import math
import re
from typing import Callable, Sequence

import numpy as np

from aurix.memory.models import (
    EpisodicRecord,
    MemoryRecord,
    MemorySearchHit,
    ProceduralRecord,
)
from aurix.memory.store import SQLiteMemoryStore


_WORD_RE = re.compile(r"[a-z0-9_]{2,}")

# Compact synonym expansion to boost offline semantic matching on common assistant concepts
_CONCEPT_ALIASES: dict[str, tuple[str, ...]] = {
    "browser": ("chrome", "brave", "edge", "firefox", "web"),
    "chrome": ("browser", "web"),
    "brave": ("browser", "web"),
    "edge": ("browser", "web"),
    "ml": ("machine", "learning", "ai"),
    "ai": ("artificial", "intelligence", "ml"),
    "ppt": ("presentation", "slides", "powerpoint", "deck"),
    "slides": ("presentation", "powerpoint", "ppt"),
    "presentation": ("slides", "powerpoint", "ppt"),
    "docs": ("documents", "folder", "directory"),
    "documents": ("docs", "folder", "directory"),
    "dev": ("development", "code", "coding", "vscode", "project"),
    "ide": ("vscode", "editor", "development"),
    "vscode": ("code", "editor", "ide", "development"),
    "music": ("song", "audio", "youtube", "media"),
    "song": ("music", "youtube", "audio"),
    "yesterday": ("previous", "recent", "last"),
    "language": ("hindi", "english", "spanish", "french", "lang"),
}


def compute_text_vector(text: str, *, dims: int = 256) -> np.ndarray:
    """Build a deterministic L2-normalized hashed feature vector using word, alias, and char n-grams."""
    vec = np.zeros(dims, dtype=np.float32)
    lowered = text.lower().strip()
    if not lowered:
        return vec

    words = _WORD_RE.findall(lowered)
    for word in words:
        _add_hashed_feature(vec, f"w:{word}", 1.4)
        for alias in _CONCEPT_ALIASES.get(word, ()):
            _add_hashed_feature(vec, f"w:{alias}", 0.55)

    # Character 3-grams & 4-grams capture morphology and typos offline
    compact = re.sub(r"\s+", " ", lowered)
    for n in (3, 4):
        if len(compact) >= n:
            for i in range(len(compact) - n + 1):
                gram = compact[i : i + n]
                _add_hashed_feature(vec, f"c{n}:{gram}", 0.4)

    norm = float(np.linalg.norm(vec))
    if norm > 1e-8:
        vec /= norm
    return vec


def _add_hashed_feature(vec: np.ndarray, feature: str, weight: float) -> None:
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
    val = int.from_bytes(digest, "little", signed=False)
    idx = val % vec.shape[0]
    sign = 1.0 if ((val >> 32) & 1) == 0 else -1.0
    vec[idx] += sign * weight


def cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """Compute cosine similarity clamped to [0.0, 1.0]."""
    denom = float(np.linalg.norm(a) * np.linalg.norm(b))
    if denom <= 1e-8:
        return 0.0
    sim = float(np.dot(a, b) / denom)
    return max(0.0, min(1.0, sim))


def text_similarity(a: str, b: str) -> float:
    """Compute combined lexical + vector similarity for duplicate/conflict detection."""
    na = re.sub(r"\s+", " ", a.lower().strip())
    nb = re.sub(r"\s+", " ", b.lower().strip())
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    seq_ratio = SequenceMatcher(None, na, nb).ratio()
    vec_sim = cosine_similarity(compute_text_vector(na), compute_text_vector(nb))
    return max(seq_ratio, 0.4 * seq_ratio + 0.6 * vec_sim)


def recency_boost(iso_timestamp: str, *, now: datetime | None = None) -> float:
    """Return a smooth recency score in [0.1, 1.0] decaying over ~30 days."""
    try:
        dt = datetime.fromisoformat(iso_timestamp)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        ref = now if now is not None else datetime.now(timezone.utc)
        age_days = max(0.0, (ref - dt).total_seconds() / 86400.0)
        return max(0.1, math.exp(-age_days / 30.0))
    except ValueError:
        return 0.5


class SemanticMemoryRetriever:
    """Combines SQLite FTS5, semantic vector similarity, recency, and confidence ranking."""

    def __init__(
        self,
        store: SQLiteMemoryStore,
        *,
        embedder: Callable[[str], Sequence[float]] | None = None,
    ) -> None:
        self.store = store
        self._embedder = embedder

    def _embed(self, text: str) -> np.ndarray:
        if self._embedder is not None:
            try:
                raw = np.asarray(self._embedder(text), dtype=np.float32)
                norm = float(np.linalg.norm(raw))
                if norm > 1e-8:
                    return raw / norm
            except Exception:
                pass
        return compute_text_vector(text)

    def search(
        self,
        query: str,
        *,
        limit: int = 8,
        category: str | None = None,
        include_episodes: bool = True,
        include_procedures: bool = True,
        include_restricted: bool = False,
        min_score: float = 0.12,
    ) -> list[MemorySearchHit]:
        """Search persistent, episodic, and procedural memories with bounded ranked output."""
        bounded_limit = max(1, min(int(limit), 25))
        clean_query = query.strip()
        if not clean_query:
            recent = self.store.list_memories(
                category=category,
                include_restricted=include_restricted,
                limit=bounded_limit,
            )
            return [
                MemorySearchHit(
                    record_type="memory",
                    record_id=rec.memory_id,
                    score=round(0.6 * recency_boost(rec.updated_at) + 0.4 * rec.confidence, 4),
                    category=rec.category,
                    content=rec.content,
                    source=rec.source,
                    created_at=rec.created_at,
                    updated_at=rec.updated_at,
                    confidence=rec.confidence,
                    record=rec,
                )
                for rec in recent
            ]

        query_vec = self._embed(clean_query)
        now = datetime.now(timezone.utc)
        hits: dict[tuple[str, str], MemorySearchHit] = {}

        # 1. FTS5 exact/prefix matches for memories
        fts_memories = dict(
            (rec.memory_id, score)
            for rec, score in self.store.search_memories_fts(
                clean_query,
                category=category,
                include_restricted=include_restricted,
                limit=bounded_limit * 3,
            )
        )

        # Evaluate candidate pool (bounded) with hybrid scoring
        candidates = self.store.list_memories(
            category=category,
            include_restricted=include_restricted,
            limit=200,
        )
        for rec in candidates:
            fts_score = fts_memories.get(rec.memory_id, 0.0)
            target_text = f"{rec.category} {rec.key or ''} {rec.content}"
            sem_score = cosine_similarity(query_vec, self._embed(target_text))
            rec_score = recency_boost(rec.updated_at, now=now)
            combined = (
                0.42 * sem_score
                + 0.30 * fts_score
                + 0.16 * rec.confidence
                + 0.12 * rec_score
            )
            if fts_score == 0.0 and sem_score < 0.18:
                continue
            if combined >= min_score:
                hits[("memory", rec.memory_id)] = MemorySearchHit(
                    record_type="memory",
                    record_id=rec.memory_id,
                    score=combined,
                    category=rec.category,
                    content=rec.content,
                    source=rec.source,
                    created_at=rec.created_at,
                    updated_at=rec.updated_at,
                    confidence=rec.confidence,
                    record=rec,
                )

        # 2. Episodic search (summaries, completed tasks, projects)
        if include_episodes:
            fts_episodes = {
                ep.episode_id: score
                for ep, score in self.store.search_episodes_fts(clean_query, limit=bounded_limit * 2)
            }
            ep_candidates = self.store.query_episodes(limit=100)
            for ep in ep_candidates:
                fts_score = fts_episodes.get(ep.episode_id, 0.0)
                ep_text = f"{ep.episode_type} {ep.title} {ep.project_name or ''} {ep.objective or ''} {ep.summary}"
                sem_score = cosine_similarity(query_vec, self._embed(ep_text))
                rec_score = recency_boost(ep.updated_at, now=now)
                combined = 0.44 * sem_score + 0.34 * fts_score + 0.22 * rec_score
                if fts_score == 0.0 and sem_score < 0.20:
                    continue
                if combined >= min_score:
                    hits[("episode", ep.episode_id)] = MemorySearchHit(
                        record_type="episode",
                        record_id=ep.episode_id,
                        score=combined,
                        category=ep.episode_type,
                        content=f"{ep.title}: {ep.summary}",
                        source=ep.source,
                        created_at=ep.created_at,
                        updated_at=ep.updated_at,
                        confidence=0.9,
                        record=ep,
                    )

        # 3. Procedural search
        if include_procedures:
            for proc in self.store.list_procedures(verified_only=True, limit=50):
                proc_text = f"{proc.name} {proc.trigger_summary} {' '.join(proc.required_tools)}"
                sem_score = cosine_similarity(query_vec, self._embed(proc_text))
                reliability = proc.success_count / max(1, proc.success_count + proc.failure_count)
                combined = 0.65 * sem_score + 0.20 * reliability + 0.15 * recency_boost(proc.updated_at, now=now)
                if sem_score >= 0.22 and combined >= min_score:
                    hits[("procedure", proc.procedure_id)] = MemorySearchHit(
                        record_type="procedure",
                        record_id=proc.procedure_id,
                        score=combined,
                        category="procedure",
                        content=f"{proc.name} ({proc.trigger_summary})",
                        source=proc.source,
                        created_at=proc.created_at,
                        updated_at=proc.updated_at,
                        confidence=reliability,
                        record=proc,
                    )

        ranked = sorted(hits.values(), key=lambda item: item.score, reverse=True)
        return ranked[:bounded_limit]
