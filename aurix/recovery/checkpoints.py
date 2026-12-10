"""M9.5 Task Checkpoints and Safe Rollback within authorized workspace boundaries."""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
import os
from pathlib import Path
import shutil
from typing import Any, Iterable
import uuid

from aurix.memory.models import utc_now_iso
from aurix.memory.task_context import TaskContextManager
from aurix.planner.task_models import ExecutionPlan, PlanStep
from aurix.security import _is_reparse_or_symlink


_MAX_BACKUP_BYTES = 25 * 1024 * 1024  # 25 MB cap per file backup


@dataclass(slots=True)
class FileBackupEntry:
    original_path: str
    backup_path: str
    existed: bool


@dataclass(slots=True)
class TaskCheckpoint:
    checkpoint_id: str
    plan_id: str
    step_id: str
    created_at: str
    step_outputs_snapshot: dict[str, dict[str, Any]]
    referenced_objects_snapshot: dict[str, str]
    steps_snapshot: list[PlanStep]
    file_backups: list[FileBackupEntry] = field(default_factory=list)
    created_artifacts: list[str] = field(default_factory=list)


class CheckpointManager:
    """Creates task state + authorized file backups before risky steps and supports verified rollback."""

    def __init__(
        self,
        workspace_dir: Path,
        *,
        allowed_dirs: Iterable[Path] = (),
    ) -> None:
        self.workspace_dir = Path(workspace_dir)
        self.allowed_dirs = tuple(Path(p) for p in allowed_dirs)
        self._checkpoint_root = self.workspace_dir / ".aurix_checkpoints"
        self._checkpoints: dict[str, TaskCheckpoint] = {}
        self._plan_latest: dict[str, str] = {}
        self._created_by_plan: dict[str, list[str]] = {}

    def _is_authorized_file(self, cand: Path) -> bool:
        if _is_reparse_or_symlink(cand):
            return False
        cand_real = Path(os.path.realpath(os.path.abspath(os.fspath(cand))))
        roots = [self.workspace_dir, *self.allowed_dirs]
        for r in roots:
            try:
                r_real = Path(os.path.realpath(os.path.abspath(os.fspath(r))))
                if os.path.commonpath([os.path.normcase(str(r_real)), os.path.normcase(str(cand_real))]) == os.path.normcase(str(r_real)):
                    return True
            except ValueError:
                continue
        return False

    def create_checkpoint(
        self,
        plan: ExecutionPlan,
        context: TaskContextManager,
        *,
        step_id: str,
        paths_to_backup: Iterable[str | Path] = (),
    ) -> TaskCheckpoint:
        """Capture ExecutionPlan states, TaskContextManager outputs, and authorized file backups."""
        cp_id = f"cp-{uuid.uuid4().hex[:10]}"
        cp_dir = self._checkpoint_root / plan.plan_id / cp_id
        backups: list[FileBackupEntry] = []

        for raw in paths_to_backup:
            p = Path(raw)
            if not self._is_authorized_file(p):
                continue
            if p.is_file():
                try:
                    if p.stat().st_size > _MAX_BACKUP_BYTES:
                        continue
                    cp_dir.mkdir(parents=True, exist_ok=True)
                    dest = cp_dir / p.name
                    idx = 1
                    while dest.exists():
                        dest = cp_dir / f"{p.stem}_{idx}{p.suffix}"
                        idx += 1
                    shutil.copy2(str(p), str(dest))
                    backups.append(
                        FileBackupEntry(
                            original_path=str(Path(os.path.realpath(p))),
                            backup_path=str(dest),
                            existed=True,
                        )
                    )
                except OSError:
                    continue

        cp = TaskCheckpoint(
            checkpoint_id=cp_id,
            plan_id=plan.plan_id,
            step_id=step_id,
            created_at=utc_now_iso(),
            step_outputs_snapshot=copy.deepcopy(context.step_outputs),
            referenced_objects_snapshot=dict(context.referenced_objects),
            steps_snapshot=copy.deepcopy(plan.steps),
            file_backups=backups,
            created_artifacts=list(self._created_by_plan.get(plan.plan_id, [])),
        )
        self._checkpoints[cp_id] = cp
        self._plan_latest[plan.plan_id] = cp_id
        return cp

    def record_created_artifact(self, plan_id: str, file_path: str) -> None:
        """Track artifacts created during a plan so rollback only cleans partial outputs from that plan."""
        p = Path(file_path)
        if not self._is_authorized_file(p):
            return
        lst = self._created_by_plan.setdefault(plan_id, [])
        if file_path not in lst:
            lst.append(file_path)

    def get_latest_checkpoint(self, plan_id: str) -> TaskCheckpoint | None:
        cp_id = self._plan_latest.get(plan_id)
        return self._checkpoints.get(cp_id) if cp_id else None

    def rollback(
        self,
        checkpoint_id: str,
        plan: ExecutionPlan | None,
        context: TaskContextManager,
        *,
        restore_files: bool = True,
        remove_created_after: bool = False,
    ) -> dict[str, Any]:
        """Restore task state cleanly to `checkpoint_id` and recover authorized file backups."""
        cp = self._checkpoints.get(checkpoint_id)
        if cp is None:
            return {
                "ok": False,
                "error_code": "CHECKPOINT_NOT_FOUND",
                "message": f"No checkpoint found with ID '{checkpoint_id}'.",
            }

        context.step_outputs = copy.deepcopy(cp.step_outputs_snapshot)
        context.referenced_objects = dict(cp.referenced_objects_snapshot)
        if plan is not None and plan.plan_id == cp.plan_id:
            plan.steps = copy.deepcopy(cp.steps_snapshot)
            plan.status = "paused"

        restored_files: list[str] = []
        removed_partials: list[str] = []

        if restore_files:
            for entry in cp.file_backups:
                orig = Path(entry.original_path)
                bak = Path(entry.backup_path)
                if entry.existed and bak.is_file() and self._is_authorized_file(orig):
                    orig.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(str(bak), str(orig))
                    if orig.is_file():
                        restored_files.append(str(orig))

        if remove_created_after:
            created_all = self._created_by_plan.get(cp.plan_id, [])
            for artifact in created_all:
                if artifact in cp.created_artifacts:
                    continue
                p = Path(artifact)
                if p.is_file() and self._is_authorized_file(p):
                    try:
                        p.unlink()
                        removed_partials.append(str(p))
                    except OSError:
                        pass

        return {
            "ok": True,
            "checkpoint_id": cp.checkpoint_id,
            "restored_files": restored_files,
            "removed_partial_artifacts": removed_partials,
            "message": (
                f"Rolled back to checkpoint '{cp.checkpoint_id}' (step '{cp.step_id}'); "
                f"restored {len(restored_files)} file(s) and cleaned {len(removed_partials)} partial output(s)."
            ),
        }
