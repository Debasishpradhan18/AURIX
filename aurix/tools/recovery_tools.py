"""M9 voice-accessible system health, recovery history, and checkpoint rollback tools."""

from __future__ import annotations

import asyncio
from typing import Any

from aurix.actions import ActionResult
from aurix.memory.task_context import TaskContextManager
from aurix.recovery.checkpoints import CheckpointManager
from aurix.recovery.health import SystemHealthMonitor
from aurix.recovery.memory import RecoveryMemoryStore


class RecoveryToolController:
    """Async non-blocking handlers exposing M9 health monitoring, recovery memory & rollback."""

    def __init__(
        self,
        *,
        health_monitor: SystemHealthMonitor,
        checkpoint_manager: CheckpointManager,
        recovery_memory: RecoveryMemoryStore,
        context: TaskContextManager,
    ) -> None:
        self.health_monitor = health_monitor
        self.checkpoint_manager = checkpoint_manager
        self.recovery_memory = recovery_memory
        self.context = context

    async def get_system_health(self, *, action_id: str) -> ActionResult:
        snap = await asyncio.to_thread(self.health_monitor.check)
        d = snap.to_dict()
        warn_text = (
            " Warnings: " + "; ".join(snap.warnings)
            if snap.warnings
            else " All monitored subsystems healthy."
        )
        return ActionResult(
            action_id=action_id,
            tool_name="get_system_health",
            status="verified",
            ok=True,
            message=(
                f"System health is {snap.status.upper()} "
                f"(CPU {d['cpu_percent']}%, RAM {d['ram_percent']}%, Disk free {d['disk_free_gb']} GB, "
                f"DB OK={snap.db_ok}, Live={snap.live_connected}).{warn_text}"
            ),
            evidence=d,
        )

    async def inspect_recovery_history(self, limit: int = 10, *, action_id: str) -> ActionResult:
        events = await asyncio.to_thread(self.recovery_memory.list_recent_events, limit=limit)
        if not events:
            return ActionResult(
                action_id=action_id,
                tool_name="inspect_recovery_history",
                status="verified",
                ok=True,
                message="No failure recovery events have been recorded yet.",
                evidence={"count": 0, "events": []},
            )
        lines = [
            f"- [{ev['created_at'][:19]}] {ev['tool_name']} ({ev['category']}/{ev['error_code']}) -> "
            f"{ev['recovery_strategy']} ({'OK' if ev['success'] else 'FAILED'}): {ev['root_cause'][:100]}"
            for ev in events[:6]
        ]
        return ActionResult(
            action_id=action_id,
            tool_name="inspect_recovery_history",
            status="verified",
            ok=True,
            message=f"Found {len(events)} recent recovery event(s):\n" + "\n".join(lines),
            evidence={"count": len(events), "events": events},
        )

    async def rollback_task_checkpoint(
        self,
        checkpoint_id: str = "",
        remove_created_outputs: bool = False,
        confirmed: bool = False,
        *,
        action_id: str,
    ) -> ActionResult:
        if remove_created_outputs and not confirmed:
            return ActionResult(
                action_id=action_id,
                tool_name="rollback_task_checkpoint",
                status="approval_required",
                ok=False,
                message="Removing newly created files during rollback requires explicit confirmation (confirmed=true).",
                error_code="CONFIRMATION_REQUIRED",
            )
        plan = self.context.active_plan
        target_id = checkpoint_id.strip()
        if not target_id and plan is not None:
            cp = self.checkpoint_manager.get_latest_checkpoint(plan.plan_id)
            target_id = cp.checkpoint_id if cp is not None else ""

        if not target_id:
            return ActionResult(
                action_id=action_id,
                tool_name="rollback_task_checkpoint",
                status="failed",
                ok=False,
                message="No active checkpoint is available to roll back.",
                error_code="CHECKPOINT_NOT_FOUND",
            )

        res = await asyncio.to_thread(
            self.checkpoint_manager.rollback,
            target_id,
            plan,
            self.context,
            restore_files=True,
            remove_created_after=bool(remove_created_outputs and confirmed),
        )
        ok = bool(res.get("ok"))
        return ActionResult(
            action_id=action_id,
            tool_name="rollback_task_checkpoint",
            status="verified" if ok else "failed",
            ok=ok,
            message=str(res.get("message", "")),
            evidence=res,
            error_code=res.get("error_code"),
        )
