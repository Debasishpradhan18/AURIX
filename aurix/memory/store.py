"""Thread-safe local SQLite + FTS5 storage backend for AURIX M6 memories."""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any

from aurix.memory.models import (
    EpisodicRecord,
    MemoryRecord,
    ProceduralRecord,
    utc_now_iso,
)


_FTS_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")


def build_fts_query(query: str) -> str:
    """Convert raw user query text into a safe FTS5 OR prefix query."""
    tokens = [tok.lower() for tok in _FTS_TOKEN_RE.findall(query) if len(tok) >= 2]
    if not tokens:
        return ""
    deduped: list[str] = []
    seen: set[str] = set()
    for tok in tokens[:12]:
        if tok not in seen:
            seen.add(tok)
            deduped.append(f'"{tok}"*')
    return " OR ".join(deduped)


class SQLiteMemoryStore:
    """Persistent local SQLite store for long-term, episodic, and procedural memories."""

    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.db_path),
            check_same_thread=False,
            timeout=10.0,
        )
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    rowid INTEGER PRIMARY KEY AUTOINCREMENT,
                    memory_id TEXT UNIQUE NOT NULL,
                    category TEXT NOT NULL,
                    key_name TEXT,
                    content TEXT NOT NULL,
                    source TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    confidence REAL NOT NULL DEFAULT 1.0,
                    sensitivity TEXT NOT NULL DEFAULT 'internal',
                    retention_policy TEXT NOT NULL DEFAULT 'long_term',
                    access_scope TEXT NOT NULL DEFAULT 'agent_readable',
                    expires_at TEXT,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    embedding_json TEXT
                );
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_memories_category ON memories(category);"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_memories_key ON memories(key_name);"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_memories_updated ON memories(updated_at);"
            )

            self._conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                    memory_id UNINDEXED,
                    category,
                    key_name,
                    content,
                    tokenize='unicode61'
                );
                """
            )

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS episodes (
                    rowid INTEGER PRIMARY KEY AUTOINCREMENT,
                    episode_id TEXT UNIQUE NOT NULL,
                    episode_type TEXT NOT NULL,
                    title TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    project_name TEXT,
                    objective TEXT,
                    outcome_status TEXT NOT NULL DEFAULT 'completed',
                    decisions_json TEXT NOT NULL DEFAULT '[]',
                    errors_json TEXT NOT NULL DEFAULT '[]',
                    artifact_paths_json TEXT NOT NULL DEFAULT '[]',
                    unfinished_steps_json TEXT NOT NULL DEFAULT '[]',
                    source TEXT NOT NULL DEFAULT 'orchestrator',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    embedding_json TEXT
                );
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_episodes_created ON episodes(created_at);"
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_episodes_project ON episodes(project_name);"
            )

            self._conn.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS episodes_fts USING fts5(
                    episode_id UNINDEXED,
                    episode_type,
                    title,
                    summary,
                    project_name,
                    objective,
                    tokenize='unicode61'
                );
                """
            )

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS procedures (
                    procedure_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    trigger_summary TEXT NOT NULL,
                    steps_json TEXT NOT NULL,
                    required_tools_json TEXT NOT NULL,
                    success_count INTEGER NOT NULL DEFAULT 1,
                    failure_count INTEGER NOT NULL DEFAULT 0,
                    verified INTEGER NOT NULL DEFAULT 1,
                    source TEXT NOT NULL DEFAULT 'verified_execution',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_used_at TEXT,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );
                """
            )

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS memory_audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    record_type TEXT NOT NULL,
                    record_id TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _log_event(self, event_type: str, record_type: str, record_id: str, summary: str) -> None:
        self._conn.execute(
            """
            INSERT INTO memory_audit_log (event_type, record_type, record_id, summary, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (event_type, record_type, record_id, summary[:240], utc_now_iso()),
        )

    # ------------------------------------------------------------------
    # Long-term Memory CRUD & FTS5 search
    # ------------------------------------------------------------------

    def upsert_memory(self, record: MemoryRecord, *, embedding: list[float] | None = None) -> MemoryRecord:
        """Insert or update a MemoryRecord and refresh its FTS5 index row."""
        embedding_json = json.dumps(embedding) if embedding is not None else None
        metadata_json = json.dumps(record.metadata or {}, ensure_ascii=False)
        with self._lock, self._conn:
            existing = self._conn.execute(
                "SELECT rowid FROM memories WHERE memory_id = ?",
                (record.memory_id,),
            ).fetchone()
            if existing is None:
                cur = self._conn.execute(
                    """
                    INSERT INTO memories (
                        memory_id, category, key_name, content, source,
                        created_at, updated_at, confidence, sensitivity,
                        retention_policy, access_scope, expires_at, metadata_json, embedding_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        record.memory_id,
                        record.category,
                        record.key,
                        record.content,
                        record.source,
                        record.created_at,
                        record.updated_at,
                        float(record.confidence),
                        record.sensitivity,
                        record.retention_policy,
                        record.access_scope,
                        record.expires_at,
                        metadata_json,
                        embedding_json,
                    ),
                )
                rowid = cur.lastrowid
                event_type = "create"
            else:
                rowid = existing["rowid"]
                self._conn.execute(
                    """
                    UPDATE memories
                    SET category = ?, key_name = ?, content = ?, source = ?,
                        updated_at = ?, confidence = ?, sensitivity = ?,
                        retention_policy = ?, access_scope = ?, expires_at = ?,
                        metadata_json = ?, embedding_json = COALESCE(?, embedding_json)
                    WHERE memory_id = ?
                    """,
                    (
                        record.category,
                        record.key,
                        record.content,
                        record.source,
                        record.updated_at,
                        float(record.confidence),
                        record.sensitivity,
                        record.retention_policy,
                        record.access_scope,
                        record.expires_at,
                        metadata_json,
                        embedding_json,
                        record.memory_id,
                    ),
                )
                self._conn.execute("DELETE FROM memories_fts WHERE rowid = ?", (rowid,))
                event_type = "update"

            self._conn.execute(
                """
                INSERT INTO memories_fts (rowid, memory_id, category, key_name, content)
                VALUES (?, ?, ?, ?, ?)
                """,
                (rowid, record.memory_id, record.category, record.key or "", record.content),
            )
            self._log_event(event_type, "memory", record.memory_id, f"{record.category}: {record.content[:80]}")
        return record

    def get_memory(self, memory_id: str) -> MemoryRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM memories WHERE memory_id = ?",
                (memory_id,),
            ).fetchone()
        return self._row_to_memory(row) if row is not None else None

    def get_memory_by_key(self, key: str, *, category: str | None = None) -> MemoryRecord | None:
        with self._lock:
            if category:
                row = self._conn.execute(
                    "SELECT * FROM memories WHERE key_name = ? AND category = ? ORDER BY updated_at DESC LIMIT 1",
                    (key, category),
                ).fetchone()
            else:
                row = self._conn.execute(
                    "SELECT * FROM memories WHERE key_name = ? ORDER BY updated_at DESC LIMIT 1",
                    (key,),
                ).fetchone()
        return self._row_to_memory(row) if row is not None else None

    def list_memories(
        self,
        *,
        category: str | None = None,
        include_restricted: bool = False,
        limit: int = 50,
    ) -> list[MemoryRecord]:
        with self._lock:
            clauses: list[str] = []
            params: list[Any] = []
            if category:
                clauses.append("category = ?")
                params.append(category)
            if not include_restricted:
                clauses.append("access_scope != 'restricted'")
            where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            params.append(max(1, min(limit, 500)))
            rows = self._conn.execute(
                f"SELECT * FROM memories {where} ORDER BY updated_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_memory(row) for row in rows]

    def search_memories_fts(
        self,
        query: str,
        *,
        category: str | None = None,
        include_restricted: bool = False,
        limit: int = 25,
    ) -> list[tuple[MemoryRecord, float]]:
        fts_query = build_fts_query(query)
        if not fts_query:
            return []
        with self._lock:
            clauses = ["memories_fts MATCH ?"]
            params: list[Any] = [fts_query]
            if category:
                clauses.append("m.category = ?")
                params.append(category)
            if not include_restricted:
                clauses.append("m.access_scope != 'restricted'")
            params.append(max(1, min(limit, 100)))
            rows = self._conn.execute(
                f"""
                SELECT m.*, bm25(memories_fts) AS bm25_score
                FROM memories_fts
                JOIN memories m ON m.rowid = memories_fts.rowid
                WHERE {' AND '.join(clauses)}
                ORDER BY bm25_score ASC
                LIMIT ?
                """,
                params,
            ).fetchall()
        results: list[tuple[MemoryRecord, float]] = []
        for row in rows:
            # BM25 in SQLite FTS5 is negative (more negative = better match)
            raw_bm25 = float(row["bm25_score"])
            norm_score = 1.0 / (1.0 + max(0.0, 2.0 + raw_bm25))
            results.append((self._row_to_memory(row), min(1.0, max(0.05, norm_score))))
        return results

    def delete_memory(self, memory_id: str) -> bool:
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT rowid, category FROM memories WHERE memory_id = ?",
                (memory_id,),
            ).fetchone()
            if row is None:
                return False
            self._conn.execute("DELETE FROM memories_fts WHERE rowid = ?", (row["rowid"],))
            self._conn.execute("DELETE FROM memories WHERE memory_id = ?", (memory_id,))
            self._log_event("delete", "memory", memory_id, f"Deleted {row['category']}")
        return True

    def purge_expired(self, now: datetime | None = None) -> int:
        now_iso = utc_now_iso(now)
        with self._lock, self._conn:
            rows = self._conn.execute(
                "SELECT rowid, memory_id FROM memories WHERE expires_at IS NOT NULL AND expires_at <= ?",
                (now_iso,),
            ).fetchall()
            for row in rows:
                self._conn.execute("DELETE FROM memories_fts WHERE rowid = ?", (row["rowid"],))
                self._conn.execute("DELETE FROM memories WHERE memory_id = ?", (row["memory_id"],))
                self._log_event("expire", "memory", row["memory_id"], "Retention policy expired")
        return len(rows)

    def clear_memories(self) -> int:
        with self._lock, self._conn:
            count = self._conn.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            self._conn.execute("DELETE FROM memories_fts")
            self._conn.execute("DELETE FROM memories")
            self._log_event("clear", "memory", "*", f"Cleared {count} memories")
        return int(count)

    # ------------------------------------------------------------------
    # Episodic Memory CRUD & FTS5 / Date Queries
    # ------------------------------------------------------------------

    def add_episode(self, episode: EpisodicRecord) -> EpisodicRecord:
        with self._lock, self._conn:
            existing = self._conn.execute(
                "SELECT rowid FROM episodes WHERE episode_id = ?",
                (episode.episode_id,),
            ).fetchone()
            decisions_json = json.dumps(episode.decisions, ensure_ascii=False)
            errors_json = json.dumps(episode.errors, ensure_ascii=False)
            artifacts_json = json.dumps(episode.artifact_paths, ensure_ascii=False)
            unfinished_json = json.dumps(episode.unfinished_steps, ensure_ascii=False)
            metadata_json = json.dumps(episode.metadata or {}, ensure_ascii=False)

            if existing is None:
                cur = self._conn.execute(
                    """
                    INSERT INTO episodes (
                        episode_id, episode_type, title, summary, project_name,
                        objective, outcome_status, decisions_json, errors_json,
                        artifact_paths_json, unfinished_steps_json, source,
                        created_at, updated_at, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        episode.episode_id,
                        episode.episode_type,
                        episode.title,
                        episode.summary,
                        episode.project_name,
                        episode.objective,
                        episode.outcome_status,
                        decisions_json,
                        errors_json,
                        artifacts_json,
                        unfinished_json,
                        episode.source,
                        episode.created_at,
                        episode.updated_at,
                        metadata_json,
                    ),
                )
                rowid = cur.lastrowid
                event_type = "create"
            else:
                rowid = existing["rowid"]
                self._conn.execute(
                    """
                    UPDATE episodes
                    SET episode_type = ?, title = ?, summary = ?, project_name = ?,
                        objective = ?, outcome_status = ?, decisions_json = ?,
                        errors_json = ?, artifact_paths_json = ?, unfinished_steps_json = ?,
                        source = ?, updated_at = ?, metadata_json = ?
                    WHERE episode_id = ?
                    """,
                    (
                        episode.episode_type,
                        episode.title,
                        episode.summary,
                        episode.project_name,
                        episode.objective,
                        episode.outcome_status,
                        decisions_json,
                        errors_json,
                        artifacts_json,
                        unfinished_json,
                        episode.source,
                        episode.updated_at,
                        metadata_json,
                        episode.episode_id,
                    ),
                )
                self._conn.execute("DELETE FROM episodes_fts WHERE rowid = ?", (rowid,))
                event_type = "update"

            self._conn.execute(
                """
                INSERT INTO episodes_fts (
                    rowid, episode_id, episode_type, title, summary, project_name, objective
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rowid,
                    episode.episode_id,
                    episode.episode_type,
                    episode.title,
                    episode.summary,
                    episode.project_name or "",
                    episode.objective or "",
                ),
            )
            self._log_event(event_type, "episode", episode.episode_id, f"{episode.episode_type}: {episode.title[:80]}")
        return episode

    def query_episodes(
        self,
        *,
        episode_type: str | None = None,
        project_name: str | None = None,
        outcome_status: str | None = None,
        start_iso: str | None = None,
        end_iso: str | None = None,
        limit: int = 20,
    ) -> list[EpisodicRecord]:
        with self._lock:
            clauses: list[str] = []
            params: list[Any] = []
            if episode_type:
                clauses.append("episode_type = ?")
                params.append(episode_type)
            if project_name:
                clauses.append("LOWER(project_name) LIKE LOWER(?)")
                params.append(f"%{project_name}%")
            if outcome_status:
                clauses.append("outcome_status = ?")
                params.append(outcome_status)
            if start_iso:
                clauses.append("created_at >= ?")
                params.append(start_iso)
            if end_iso:
                clauses.append("created_at <= ?")
                params.append(end_iso)
            where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            params.append(max(1, min(limit, 200)))
            rows = self._conn.execute(
                f"SELECT * FROM episodes {where} ORDER BY created_at DESC LIMIT ?",
                params,
            ).fetchall()
        return [self._row_to_episode(row) for row in rows]

    def search_episodes_fts(self, query: str, *, limit: int = 15) -> list[tuple[EpisodicRecord, float]]:
        fts_query = build_fts_query(query)
        if not fts_query:
            return []
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT e.*, bm25(episodes_fts) AS bm25_score
                FROM episodes_fts
                JOIN episodes e ON e.rowid = episodes_fts.rowid
                WHERE episodes_fts MATCH ?
                ORDER BY bm25_score ASC
                LIMIT ?
                """,
                (fts_query, max(1, min(limit, 100))),
            ).fetchall()
        results: list[tuple[EpisodicRecord, float]] = []
        for row in rows:
            raw_bm25 = float(row["bm25_score"])
            norm_score = 1.0 / (1.0 + max(0.0, 2.0 + raw_bm25))
            results.append((self._row_to_episode(row), min(1.0, max(0.05, norm_score))))
        return results

    def delete_episode(self, episode_id: str) -> bool:
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT rowid, title FROM episodes WHERE episode_id = ?",
                (episode_id,),
            ).fetchone()
            if row is None:
                return False
            self._conn.execute("DELETE FROM episodes_fts WHERE rowid = ?", (row["rowid"],))
            self._conn.execute("DELETE FROM episodes WHERE episode_id = ?", (episode_id,))
            self._log_event("delete", "episode", episode_id, f"Deleted episode {row['title'][:60]}")
        return True

    def clear_episodes(self) -> int:
        with self._lock, self._conn:
            count = self._conn.execute("SELECT COUNT(*) FROM episodes").fetchone()[0]
            self._conn.execute("DELETE FROM episodes_fts")
            self._conn.execute("DELETE FROM episodes")
            self._log_event("clear", "episode", "*", f"Cleared {count} episodes")
        return int(count)

    # ------------------------------------------------------------------
    # Procedural Memory CRUD
    # ------------------------------------------------------------------

    def upsert_procedure(self, procedure: ProceduralRecord) -> ProceduralRecord:
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO procedures (
                    procedure_id, name, trigger_summary, steps_json, required_tools_json,
                    success_count, failure_count, verified, source,
                    created_at, updated_at, last_used_at, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(procedure_id) DO UPDATE SET
                    name = excluded.name,
                    trigger_summary = excluded.trigger_summary,
                    steps_json = excluded.steps_json,
                    required_tools_json = excluded.required_tools_json,
                    success_count = excluded.success_count,
                    failure_count = excluded.failure_count,
                    verified = excluded.verified,
                    source = excluded.source,
                    updated_at = excluded.updated_at,
                    last_used_at = excluded.last_used_at,
                    metadata_json = excluded.metadata_json
                """,
                (
                    procedure.procedure_id,
                    procedure.name,
                    procedure.trigger_summary,
                    json.dumps(procedure.steps, ensure_ascii=False),
                    json.dumps(procedure.required_tools, ensure_ascii=False),
                    int(procedure.success_count),
                    int(procedure.failure_count),
                    1 if procedure.verified else 0,
                    procedure.source,
                    procedure.created_at,
                    procedure.updated_at,
                    procedure.last_used_at,
                    json.dumps(procedure.metadata or {}, ensure_ascii=False),
                ),
            )
            self._log_event("upsert", "procedure", procedure.procedure_id, procedure.name[:80])
        return procedure

    def get_procedure(self, procedure_id: str) -> ProceduralRecord | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM procedures WHERE procedure_id = ?",
                (procedure_id,),
            ).fetchone()
        return self._row_to_procedure(row) if row is not None else None

    def list_procedures(self, *, verified_only: bool = False, limit: int = 50) -> list[ProceduralRecord]:
        with self._lock:
            where = "WHERE verified = 1" if verified_only else ""
            rows = self._conn.execute(
                f"SELECT * FROM procedures {where} ORDER BY success_count DESC, updated_at DESC LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
        return [self._row_to_procedure(row) for row in rows]

    def delete_procedure(self, procedure_id: str) -> bool:
        with self._lock, self._conn:
            cur = self._conn.execute("DELETE FROM procedures WHERE procedure_id = ?", (procedure_id,))
            if cur.rowcount:
                self._log_event("delete", "procedure", procedure_id, "Deleted procedure")
                return True
        return False

    def get_audit_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM memory_audit_log ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 500)),),
            ).fetchall()
        return [dict(row) for row in rows]

    # ------------------------------------------------------------------
    # Row mappers
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_memory(row: sqlite3.Row) -> MemoryRecord:
        return MemoryRecord(
            memory_id=row["memory_id"],
            category=row["category"],
            content=row["content"],
            source=row["source"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            confidence=float(row["confidence"]),
            sensitivity=row["sensitivity"],
            retention_policy=row["retention_policy"],
            access_scope=row["access_scope"],
            key=row["key_name"],
            expires_at=row["expires_at"],
            metadata=json.loads(row["metadata_json"] or "{}"),
        )

    @staticmethod
    def _row_to_episode(row: sqlite3.Row) -> EpisodicRecord:
        return EpisodicRecord(
            episode_id=row["episode_id"],
            episode_type=row["episode_type"],
            title=row["title"],
            summary=row["summary"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            project_name=row["project_name"],
            objective=row["objective"],
            outcome_status=row["outcome_status"],
            decisions=json.loads(row["decisions_json"] or "[]"),
            errors=json.loads(row["errors_json"] or "[]"),
            artifact_paths=json.loads(row["artifact_paths_json"] or "[]"),
            unfinished_steps=json.loads(row["unfinished_steps_json"] or "[]"),
            source=row["source"],
            metadata=json.loads(row["metadata_json"] or "{}"),
        )

    @staticmethod
    def _row_to_procedure(row: sqlite3.Row) -> ProceduralRecord:
        return ProceduralRecord(
            procedure_id=row["procedure_id"],
            name=row["name"],
            trigger_summary=row["trigger_summary"],
            steps=json.loads(row["steps_json"] or "[]"),
            required_tools=json.loads(row["required_tools_json"] or "[]"),
            success_count=int(row["success_count"]),
            failure_count=int(row["failure_count"]),
            verified=bool(row["verified"]),
            source=row["source"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
            last_used_at=row["last_used_at"],
            metadata=json.loads(row["metadata_json"] or "{}"),
        )
