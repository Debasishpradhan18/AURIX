"""M7.4 Persistent SQLite store for versioned reusable workflows, runs, and learned pattern counts."""

from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import threading
from typing import Any
import uuid

from aurix.memory.models import utc_now_iso
from aurix.memory.semantic import text_similarity
from aurix.security import redact_secrets
from aurix.workflows.extractor import compute_workflow_diff
from aurix.workflows.models import WorkflowDiff, WorkflowStepSpec, WorkflowVersionRecord


class WorkflowStore:
    """Thread-safe SQLite repository storing versioned workflows inside the shared AURIX database."""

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
            self._conn.execute("PRAGMA foreign_keys=ON;")

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS workflows (
                    workflow_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    active_version INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    deleted INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL DEFAULT '{}'
                );
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflows_name ON workflows(name, deleted);"
            )

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS workflow_versions (
                    workflow_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    definition_json TEXT NOT NULL,
                    approved INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    change_note TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (workflow_id, version)
                );
                """
            )

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS workflow_runs (
                    run_id TEXT PRIMARY KEY,
                    workflow_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    inputs_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    failure_reason TEXT,
                    started_at TEXT NOT NULL,
                    finished_at TEXT NOT NULL
                );
                """
            )
            self._conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_workflow_runs_wf ON workflow_runs(workflow_id, finished_at DESC);"
            )

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS workflow_pattern_counts (
                    signature TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    occurrence_count INTEGER NOT NULL DEFAULT 1,
                    sample_steps_json TEXT NOT NULL DEFAULT '[]',
                    last_seen_at TEXT NOT NULL,
                    dismissed INTEGER NOT NULL DEFAULT 0,
                    promoted_workflow_id TEXT
                );
                """
            )

            self._conn.execute(
                """
                CREATE TABLE IF NOT EXISTS workflow_audit_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    workflow_id TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _audit(self, event_type: str, workflow_id: str, summary: str) -> None:
        safe = redact_secrets(summary[:240], self.secrets_to_redact)
        self._conn.execute(
            """
            INSERT INTO workflow_audit_log (event_type, workflow_id, summary, created_at)
            VALUES (?, ?, ?, ?)
            """,
            (event_type, workflow_id, safe, utc_now_iso()),
        )

    # ------------------------------------------------------------------
    # Versioned Workflow CRUD
    # ------------------------------------------------------------------

    def save_workflow(self, record: WorkflowVersionRecord) -> WorkflowVersionRecord:
        """Persist a new workflow or save an updated version cleanly."""
        now_iso = utc_now_iso()
        record.updated_at = now_iso
        def_json = json.dumps(record.to_dict(), ensure_ascii=False)
        with self._lock, self._conn:
            existing = self._conn.execute(
                "SELECT workflow_id, active_version FROM workflows WHERE workflow_id = ?",
                (record.workflow_id,),
            ).fetchone()
            if existing is None:
                self._conn.execute(
                    """
                    INSERT INTO workflows (workflow_id, name, description, active_version, created_at, updated_at, deleted, metadata_json)
                    VALUES (?, ?, ?, ?, ?, ?, 0, ?)
                    """,
                    (
                        record.workflow_id,
                        record.name,
                        record.description,
                        record.version,
                        record.created_at,
                        now_iso,
                        json.dumps(record.metadata or {}, ensure_ascii=False),
                    ),
                )
            elif record.is_active and record.approved:
                self._conn.execute(
                    """
                    UPDATE workflows
                    SET name = ?, description = ?, active_version = ?, updated_at = ?, deleted = 0, metadata_json = ?
                    WHERE workflow_id = ?
                    """,
                    (
                        record.name,
                        record.description,
                        record.version,
                        now_iso,
                        json.dumps(record.metadata or {}, ensure_ascii=False),
                        record.workflow_id,
                    ),
                )

            self._conn.execute(
                """
                INSERT OR REPLACE INTO workflow_versions (workflow_id, version, definition_json, approved, created_at, change_note)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    record.workflow_id,
                    record.version,
                    def_json,
                    1 if record.approved else 0,
                    now_iso,
                    record.change_note,
                ),
            )
            self._audit("save_version", record.workflow_id, f"Saved v{record.version} (approved={record.approved}): {record.name}")
        return record

    def get_workflow(
        self,
        identifier: str,
        *,
        version: int | None = None,
        include_deleted: bool = False,
    ) -> WorkflowVersionRecord | None:
        """Retrieve a workflow by ID, exact name, or highest semantic/fuzzy name match."""
        clean = (identifier or "").strip()
        if not clean:
            return None
        with self._lock:
            del_filter = "" if include_deleted else "AND deleted = 0"
            row = self._conn.execute(
                f"SELECT * FROM workflows WHERE (workflow_id = ? OR LOWER(name) = LOWER(?)) {del_filter} LIMIT 1",
                (clean, clean),
            ).fetchone()

            if row is None:
                candidates = self._conn.execute(
                    f"SELECT * FROM workflows WHERE 1=1 {del_filter}"
                ).fetchall()
                best_row = None
                best_score = 0.0
                for cand in candidates:
                    score = max(
                        text_similarity(clean, cand["name"]),
                        0.85 * text_similarity(clean, f"{cand['name']} {cand['description']}"),
                    )
                    if clean.lower() in cand["name"].lower():
                        score = max(score, 0.90)
                    if score > best_score:
                        best_score = score
                        best_row = cand
                if best_row is not None and best_score >= 0.42:
                    row = best_row

            if row is None:
                return None

            target_ver = version if version is not None else int(row["active_version"])
            ver_row = self._conn.execute(
                "SELECT * FROM workflow_versions WHERE workflow_id = ? AND version = ?",
                (row["workflow_id"], target_ver),
            ).fetchone()
            if ver_row is None:
                return None

            rec = WorkflowVersionRecord.from_dict(json.loads(ver_row["definition_json"]))
            rec.approved = bool(ver_row["approved"])
            rec.is_active = (int(ver_row["version"]) == int(row["active_version"])) and not bool(row["deleted"])
            return rec

    def list_workflows(self, *, include_deleted: bool = False, limit: int = 50) -> list[WorkflowVersionRecord]:
        with self._lock:
            where = "" if include_deleted else "WHERE w.deleted = 0"
            rows = self._conn.execute(
                f"""
                SELECT w.active_version, w.deleted, v.definition_json, v.approved
                FROM workflows w
                JOIN workflow_versions v
                  ON v.workflow_id = w.workflow_id AND v.version = w.active_version
                {where}
                ORDER BY w.updated_at DESC
                LIMIT ?
                """,
                (max(1, min(limit, 200)),),
            ).fetchall()
        results: list[WorkflowVersionRecord] = []
        for r in rows:
            rec = WorkflowVersionRecord.from_dict(json.loads(r["definition_json"]))
            rec.approved = bool(r["approved"])
            rec.is_active = not bool(r["deleted"])
            results.append(rec)
        return results

    def list_versions(self, workflow_id: str) -> list[WorkflowVersionRecord]:
        with self._lock:
            wf_row = self._conn.execute(
                "SELECT active_version, deleted FROM workflows WHERE workflow_id = ?",
                (workflow_id,),
            ).fetchone()
            if wf_row is None:
                return []
            rows = self._conn.execute(
                "SELECT * FROM workflow_versions WHERE workflow_id = ? ORDER BY version ASC",
                (workflow_id,),
            ).fetchall()
        out: list[WorkflowVersionRecord] = []
        for r in rows:
            rec = WorkflowVersionRecord.from_dict(json.loads(r["definition_json"]))
            rec.approved = bool(r["approved"])
            rec.is_active = (int(r["version"]) == int(wf_row["active_version"])) and not bool(wf_row["deleted"])
            out.append(rec)
        return out

    def approve_and_activate_version(self, workflow_id: str, version: int) -> WorkflowVersionRecord | None:
        """Promote a proposed draft version (e.g., adaptive fix or optimization) as the active version."""
        with self._lock, self._conn:
            ver_row = self._conn.execute(
                "SELECT * FROM workflow_versions WHERE workflow_id = ? AND version = ?",
                (workflow_id, version),
            ).fetchone()
            if ver_row is None:
                return None
            rec = WorkflowVersionRecord.from_dict(json.loads(ver_row["definition_json"]))
            rec.approved = True
            rec.is_active = True
            rec.updated_at = utc_now_iso()
            self._conn.execute(
                "UPDATE workflow_versions SET approved = 1, definition_json = ? WHERE workflow_id = ? AND version = ?",
                (json.dumps(rec.to_dict(), ensure_ascii=False), workflow_id, version),
            )
            self._conn.execute(
                "UPDATE workflows SET name = ?, description = ?, active_version = ?, updated_at = ? WHERE workflow_id = ?",
                (rec.name, rec.description, version, rec.updated_at, workflow_id),
            )
            self._audit("activate_version", workflow_id, f"Activated approved v{version}")
            return rec

    def restore_version(self, workflow_id_or_name: str, target_version: int | None = None) -> WorkflowVersionRecord | None:
        """Roll back to a specific previous version (or `active_version - 1` when omitted)."""
        current = self.get_workflow(workflow_id_or_name)
        if current is None:
            return None
        versions = self.list_versions(current.workflow_id)
        if not versions:
            return None
        desired = target_version if target_version is not None else max(1, current.version - 1)
        target_rec = next((v for v in versions if v.version == desired), None)
        if target_rec is None:
            return None
        res = self.approve_and_activate_version(current.workflow_id, target_rec.version)
        if res is not None:
            with self._lock, self._conn:
                self._audit("rollback", current.workflow_id, f"Rolled back from v{current.version} to v{res.version}")
        return res

    def compare_versions(
        self,
        workflow_id_or_name: str,
        from_version: int | None = None,
        to_version: int | None = None,
    ) -> WorkflowDiff | None:
        """Return structured diff between two versions (defaults to previous approved vs latest)."""
        current = self.get_workflow(workflow_id_or_name)
        if current is None:
            return None
        versions = self.list_versions(current.workflow_id)
        if len(versions) < 2:
            return WorkflowDiff(
                workflow_id=current.workflow_id,
                from_version=current.version,
                to_version=current.version,
                summary=f"Workflow '{current.name}' only has 1 version (v{current.version}).",
            )
        to_v = to_version if to_version is not None else versions[-1].version
        from_v = from_version if from_version is not None else max(1, to_v - 1)
        old_rec = next((v for v in versions if v.version == from_v), versions[0])
        new_rec = next((v for v in versions if v.version == to_v), versions[-1])
        return compute_workflow_diff(old_rec, new_rec)

    def delete_workflow(self, identifier: str) -> dict[str, Any]:
        """Delete a workflow and remove it from active retrieval permanently."""
        target = self.get_workflow(identifier)
        if target is None:
            return {
                "ok": False,
                "error_code": "WORKFLOW_NOT_FOUND",
                "message": f"No active workflow matching '{identifier}' was found.",
            }
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM workflow_runs WHERE workflow_id = ?", (target.workflow_id,))
            self._conn.execute("DELETE FROM workflow_versions WHERE workflow_id = ?", (target.workflow_id,))
            self._conn.execute("DELETE FROM workflows WHERE workflow_id = ?", (target.workflow_id,))
            self._audit("delete", target.workflow_id, f"Deleted workflow '{target.name}'")
        return {
            "ok": True,
            "workflow_id": target.workflow_id,
            "name": target.name,
            "message": f"Deleted workflow '{target.name}' ({target.workflow_id}) and removed it from active retrieval.",
        }

    # ------------------------------------------------------------------
    # Execution History & Learned Pattern Tracking
    # ------------------------------------------------------------------

    def record_run(
        self,
        *,
        workflow_id: str,
        version: int,
        inputs: dict[str, Any],
        status: str,
        summary: str,
        failure_reason: str | None = None,
        started_at: str | None = None,
    ) -> None:
        now_iso = utc_now_iso()
        safe_summary = redact_secrets(summary[:500], self.secrets_to_redact)
        safe_err = redact_secrets(failure_reason[:400], self.secrets_to_redact) if failure_reason else None
        run_id = f"run-{uuid.uuid4().hex[:10]}"
        with self._lock, self._conn:
            self._conn.execute(
                """
                INSERT INTO workflow_runs (run_id, workflow_id, version, inputs_json, status, summary, failure_reason, started_at, finished_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    workflow_id,
                    version,
                    json.dumps(inputs, ensure_ascii=False, default=str),
                    status,
                    safe_summary,
                    safe_err,
                    started_at or now_iso,
                    now_iso,
                ),
            )
            # Update stats on active version record cleanly
            ver_row = self._conn.execute(
                "SELECT definition_json FROM workflow_versions WHERE workflow_id = ? AND version = ?",
                (workflow_id, version),
            ).fetchone()
            if ver_row is not None:
                rec = WorkflowVersionRecord.from_dict(json.loads(ver_row["definition_json"]))
                if status == "completed":
                    rec.success_count += 1
                    rec.last_error = None
                elif status in {"failed", "precondition_failed"}:
                    rec.failure_count += 1
                    rec.last_error = safe_err or safe_summary
                rec.updated_at = now_iso
                self._conn.execute(
                    "UPDATE workflow_versions SET definition_json = ? WHERE workflow_id = ? AND version = ?",
                    (json.dumps(rec.to_dict(), ensure_ascii=False), workflow_id, version),
                )
            self._audit("run", workflow_id, f"v{version} -> {status}: {safe_summary[:100]}")

    def get_runs(self, workflow_id: str, *, limit: int = 10) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM workflow_runs
                WHERE workflow_id = ?
                ORDER BY finished_at DESC
                LIMIT ?
                """,
                (workflow_id, max(1, min(limit, 50))),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["inputs"] = json.loads(item.pop("inputs_json", "{}") or "{}")
            out.append(item)
        return out

    def record_pattern_occurrence(
        self,
        *,
        signature: str,
        title: str,
        steps: list[WorkflowStepSpec],
    ) -> int:
        now_iso = utc_now_iso()
        steps_json = json.dumps([s.to_dict() for s in steps], ensure_ascii=False)
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT occurrence_count FROM workflow_pattern_counts WHERE signature = ?",
                (signature,),
            ).fetchone()
            if row is None:
                self._conn.execute(
                    """
                    INSERT INTO workflow_pattern_counts (signature, title, occurrence_count, sample_steps_json, last_seen_at, dismissed)
                    VALUES (?, ?, 1, ?, ?, 0)
                    """,
                    (signature, title[:120], steps_json, now_iso),
                )
                return 1
            new_count = int(row["occurrence_count"]) + 1
            self._conn.execute(
                """
                UPDATE workflow_pattern_counts
                SET occurrence_count = ?, sample_steps_json = ?, last_seen_at = ?
                WHERE signature = ?
                """,
                (new_count, steps_json, now_iso, signature),
            )
            return new_count

    def list_automation_candidates(self, *, min_occurrences: int = 2) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM workflow_pattern_counts
                WHERE occurrence_count >= ? AND dismissed = 0 AND promoted_workflow_id IS NULL
                ORDER BY occurrence_count DESC, last_seen_at DESC
                LIMIT 10
                """,
                (int(min_occurrences),),
            ).fetchall()
        out: list[dict[str, Any]] = []
        for r in rows:
            item = dict(r)
            item["steps"] = [
                WorkflowStepSpec.from_dict(s)
                for s in json.loads(item.pop("sample_steps_json", "[]") or "[]")
            ]
            out.append(item)
        return out

    def mark_pattern_promoted(self, signature: str, workflow_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE workflow_pattern_counts SET promoted_workflow_id = ? WHERE signature = ?",
                (workflow_id, signature),
            )

    def get_audit_logs(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM workflow_audit_log ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 200)),),
            ).fetchall()
        return [dict(r) for r in rows]
