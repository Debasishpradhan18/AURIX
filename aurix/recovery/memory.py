"""M9.7 Persistent Recovery Memory learning which recovery strategies succeed across sessions."""

from __future__ import annotations

from pathlib import Path
import sqlite3
import threading
from typing import Any

from aurix.memory.extractor import contains_secret_pattern
from aurix.memory.models import utc_now_iso
from aurix.security import redact_secrets


class RecoveryMemoryStore:
    """Thread-safe SQLite store recording error patterns, recovery attempts, and success rates."""

    def __init__(self, db_path: str | Path, *, secrets_to_redact: tuple[str, ...] = ()) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.secrets_to_redact = secrets_to_redact
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False, timeout=10.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA synchronous=NORMAL;")
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS recovery_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    plan_id TEXT NOT NULL,
                    step_id TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    error_code TEXT NOT NULL,
                    category TEXT NOT NULL,
                    root_cause TEXT NOT NULL,
                    recovery_strategy TEXT NOT NULL,
                    recovery_tool TEXT NOT NULL,
                    success INTEGER NOT NULL,
                    duration_ms REAL NOT NULL DEFAULT 0.0,
                    created_at TEXT NOT NULL
                );
                """
            )
            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS recovery_patterns (
                    pattern_key TEXT PRIMARY KEY,
                    category TEXT NOT NULL,
                    tool_name TEXT NOT NULL,
                    error_code TEXT NOT NULL,
                    recovery_strategy TEXT NOT NULL,
                    recovery_tool TEXT NOT NULL,
                    success_count INTEGER NOT NULL DEFAULT 0,
                    failure_count INTEGER NOT NULL DEFAULT 0,
                    last_used_at TEXT NOT NULL
                );
                """
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _scrub(self, text: str) -> str:
        safe = redact_secrets(text, self.secrets_to_redact)
        if contains_secret_pattern(safe):
            return "[REDACTED_SENSITIVE_DETAIL]"
        return safe[:350]

    def record_attempt(
        self,
        *,
        plan_id: str,
        step_id: str,
        tool_name: str,
        error_code: str,
        category: str,
        root_cause: str,
        recovery_strategy: str,
        recovery_tool: str,
        success: bool,
        duration_ms: float = 0.0,
    ) -> None:
        """Persist a recovery attempt and update pattern success/failure counters (secret-safe)."""
        now_iso = utc_now_iso()
        safe_cause = self._scrub(root_cause)
        pattern_key = f"{category}|{tool_name}|{error_code}|{recovery_strategy}|{recovery_tool}"
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO recovery_events (
                    plan_id, step_id, tool_name, error_code, category, root_cause,
                    recovery_strategy, recovery_tool, success, duration_ms, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    plan_id,
                    step_id,
                    tool_name,
                    error_code,
                    category,
                    safe_cause,
                    recovery_strategy,
                    recovery_tool,
                    1 if success else 0,
                    float(duration_ms),
                    now_iso,
                ),
            )
            existing = self._conn.execute(
                "SELECT success_count, failure_count FROM recovery_patterns WHERE pattern_key = ?",
                (pattern_key,),
            ).fetchone()
            if existing is None:
                self._conn.execute(
                    """
                    INSERT INTO recovery_patterns (
                        pattern_key, category, tool_name, error_code,
                        recovery_strategy, recovery_tool, success_count, failure_count, last_used_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        pattern_key,
                        category,
                        tool_name,
                        error_code,
                        recovery_strategy,
                        recovery_tool,
                        1 if success else 0,
                        0 if success else 1,
                        now_iso,
                    ),
                )
            else:
                sc = int(existing["success_count"]) + (1 if success else 0)
                fc = int(existing["failure_count"]) + (0 if success else 1)
                self._conn.execute(
                    """
                    UPDATE recovery_patterns
                    SET success_count = ?, failure_count = ?, last_used_at = ?
                    WHERE pattern_key = ?
                    """,
                    (sc, fc, now_iso, pattern_key),
                )

    def get_preferred_recoveries(
        self,
        *,
        category: str,
        tool_name: str,
        error_code: str,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Return past proven recovery strategies ranked by success rate and success count."""
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM recovery_patterns
                WHERE category = ? AND tool_name = ? AND success_count > 0
                ORDER BY (success_count - failure_count) DESC, success_count DESC, last_used_at DESC
                LIMIT ?
                """,
                (category, tool_name, max(1, min(limit, 20))),
            ).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            total = max(1, int(r["success_count"]) + int(r["failure_count"]))
            rate = int(r["success_count"]) / total
            if rate >= 0.4 or r["error_code"] == error_code:
                item = dict(r)
                item["success_rate"] = round(rate, 2)
                results.append(item)
        return results

    def list_recent_events(self, *, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM recovery_events ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 100)),),
            ).fetchall()
        return [dict(r) for r in rows]
