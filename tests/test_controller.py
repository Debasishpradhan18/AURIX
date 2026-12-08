"""Offline unit tests for TaskController policy, deduplication, timeout, and cancellation."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
from pathlib import Path
import tempfile
import time
import unittest

from aurix.actions import ActionExecutor
from aurix.controller import TaskController, TaskState


class TestTaskController(unittest.IsolatedAsyncioTestCase):
    """Tests for independent policy validation, idempotency, timeouts, and stop."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name) / "workspace"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    async def test_unknown_tool_and_bad_args_rejected_by_policy(self) -> None:
        executor = ActionExecutor(self.workspace)
        controller = TaskController(executor)

        unknown = await controller.execute_tool("run_shell", {"cmd": "dir"}, action_id="c-1")
        self.assertFalse(unknown.ok)
        self.assertEqual(unknown.error_code, "UNKNOWN_TOOL")

        extra_arg = await controller.execute_tool(
            "get_local_time", {"timezone": "UTC"}, action_id="c-2"
        )
        self.assertFalse(extra_arg.ok)
        self.assertEqual(extra_arg.error_code, "INVALID_ARGUMENT")

    async def test_duplicate_action_id_does_not_repeat_side_effect(self) -> None:
        launches: list[list[str]] = []
        executor = ActionExecutor(
            self.workspace,
            process_launcher=lambda cmd: launches.append(cmd) or 101,
        )
        controller = TaskController(executor)

        first = await controller.execute_tool("open_app", {"app_name": "calc"}, action_id="dup-1")
        second = await controller.execute_tool("open_app", {"app_name": "calc"}, action_id="dup-1")

        self.assertEqual(len(launches), 1)
        self.assertEqual(first.action_id, second.action_id)
        self.assertTrue(second.evidence.get("duplicate_suppressed"))

    async def test_sequential_tool_chain_open_calculator_and_time(self) -> None:
        launches: list[list[str]] = []
        fixed = datetime(2026, 12, 8, 9, 15, 0, tzinfo=timezone.utc)
        executor = ActionExecutor(
            self.workspace,
            process_launcher=lambda cmd: launches.append(cmd) or 202,
            clock=lambda: fixed,
        )
        controller = TaskController(executor)

        app_res = await controller.execute_tool(
            "open_app", {"app_name": "calculator"}, action_id="seq-1"
        )
        time_res = await controller.execute_tool("get_local_time", {}, action_id="seq-2")

        self.assertEqual(launches, [["calc.exe"]])
        self.assertEqual(app_res.status, "unverified")
        self.assertEqual(time_res.status, "verified")
        self.assertEqual(len(controller.history), 2)

    async def test_local_cancel_all_cancels_running_and_subsequent_actions(self) -> None:
        def slow_launcher(_cmd: list[str]) -> int:
            time.sleep(1.5)
            return 303

        executor = ActionExecutor(self.workspace, process_launcher=slow_launcher)
        controller = TaskController(executor, tool_timeout_seconds=5.0)

        task = asyncio.create_task(
            controller.execute_tool("open_app", {"app_name": "notepad"}, action_id="slow-1")
        )
        await asyncio.sleep(0.05)
        cancelled = controller.cancel_all()
        result = await task

        self.assertIn("slow-1", cancelled)
        self.assertEqual(result.status, "cancelled")
        self.assertEqual(controller.state, TaskState.CANCELLED)

        blocked = await controller.execute_tool("get_local_time", {}, action_id="after-stop")
        self.assertEqual(blocked.status, "cancelled")

    async def test_tool_timeout_returns_failed_result(self) -> None:
        def very_slow_launcher(_cmd: list[str]) -> int:
            time.sleep(0.5)
            return 404

        executor = ActionExecutor(self.workspace, process_launcher=very_slow_launcher)
        controller = TaskController(executor, tool_timeout_seconds=0.05)

        result = await controller.execute_tool("open_app", {"app_name": "notepad"}, action_id="to-1")
        self.assertFalse(result.ok)
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.error_code, "TOOL_TIMEOUT")


if __name__ == "__main__":
    unittest.main()
