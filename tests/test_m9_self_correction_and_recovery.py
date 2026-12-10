"""Comprehensive M9 tests for Failure Detection, RCA, Recovery Planning, Checkpoints, Health & Recovery Memory."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from aurix.actions import ActionExecutor, ActionResult
from aurix.config import AurixConfig
from aurix.controller import TaskController
from aurix.memory import TaskContextManager
from aurix.orchestrator import OrchestrationEngine, OrchestratorState
from aurix.planner import IntentAnalyzer, TaskPlanner
from aurix.planner.task_models import ExecutionPlan, PlanStep, RetryPolicy
from aurix.recovery import (
    CheckpointManager,
    FailureCategory,
    FailureDetector,
    RecoveryMemoryStore,
    RecoveryPlanner,
    RootCauseAnalyzer,
    SystemHealthMonitor,
)
from aurix.tools.builtin import attach_recovery_tools, create_default_registry
from aurix.tools.registry import ToolParam, ToolRegistry, ToolSpec


class TestM9SelfCorrectionCore(unittest.TestCase):
    def test_failure_detection_rca_and_health_correlation(self) -> None:
        detector = FailureDetector()
        rca = RootCauseAnalyzer()

        # 1. Timeout + high RAM pressure -> diagnoses RESOURCE_PRESSURE
        step = PlanStep(step_id="s1", description="Open heavy site", tool_name="browser_open_url", tool_args={"url": "https://example.com"})
        res_to = ActionResult(action_id="a1", tool_name="browser_open_url", status="failed", ok=False, message="Timed out after 25s", error_code="TOOL_TIMEOUT")
        sig = detector.detect(step, res_to, elapsed_seconds=25.0)
        self.assertIsNotNone(sig)
        assert sig is not None
        self.assertEqual(sig.category, FailureCategory.TIMEOUT)

        with tempfile.TemporaryDirectory() as tmp:
            health_mon = SystemHealthMonitor(
                workspace_dir=Path(tmp),
                metrics_provider=lambda: (94.0, 95.5, 25.0, 210.0),
                audio_probe=lambda: True,
                db_probe=lambda: True,
                live_probe=lambda: True,
            )
            hs = health_mon.check()
            self.assertEqual(hs.status, "degraded")

            report = rca.analyze(sig, health=hs, prior_attempts=0)
            self.assertEqual(report.category, FailureCategory.RESOURCE_PRESSURE)
            self.assertTrue(report.is_recoverable)
            self.assertEqual(report.recommended_strategy, "RETRY_WITH_BACKOFF")

            # Critical low disk check
            crit_mon = SystemHealthMonitor(
                workspace_dir=Path(tmp),
                metrics_provider=lambda: (20.0, 40.0, 0.25, 180.0),
                db_probe=lambda: True,
            )
            self.assertEqual(crit_mon.check().status, "critical")

        # 2. Policy violations must NEVER be treated as recoverable
        pol_step = PlanStep(step_id="s2", description="Escape", tool_name="read_document", tool_args={})
        pol_res = ActionResult(action_id="a2", tool_name="read_document", status="failed", ok=False, message="Path traversal blocked", error_code="PATH_TRAVERSAL")
        pol_sig = detector.detect(pol_step, pol_res)
        assert pol_sig is not None
        self.assertTrue(pol_sig.is_policy_block)
        pol_report = rca.analyze(pol_sig)
        self.assertFalse(pol_report.is_recoverable)
        self.assertEqual(pol_report.recommended_strategy, "ABORT_SAFELY")

    def test_checkpoints_backup_and_verified_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            target = ws / "report.txt"
            target.write_text("ORIGINAL_CONTENT", encoding="utf-8")
            partial = ws / "corrupt_partial.txt"

            cp_mgr = CheckpointManager(ws)
            ctx = TaskContextManager()
            ctx.step_outputs["s0"] = {"text": "prior"}
            plan = ExecutionPlan(
                plan_id="plan-rb1",
                objective="Update report safely",
                intent_category="general",
                steps=[PlanStep(step_id="s1", description="Edit report", tool_name="create_document")],
            )
            cp = cp_mgr.create_checkpoint(plan, ctx, step_id="s1", paths_to_backup=[target])

            # Simulate step mutating file and writing partial output then failing
            target.write_text("CORRUPTED_PARTIAL", encoding="utf-8")
            partial.write_text("half written", encoding="utf-8")
            cp_mgr.record_created_artifact(plan.plan_id, str(partial))
            ctx.step_outputs["s1"] = {"text": "bad"}

            rb = cp_mgr.rollback(cp.checkpoint_id, plan, ctx, restore_files=True, remove_created_after=True)
            self.assertTrue(rb["ok"])
            self.assertEqual(target.read_text(encoding="utf-8"), "ORIGINAL_CONTENT")
            self.assertFalse(partial.exists())
            self.assertNotIn("s1", ctx.step_outputs)

    def test_recovery_memory_persists_scrubs_and_prioritizes_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "rec.db"
            mem = RecoveryMemoryStore(db_path, secrets_to_redact=("MYSECRET123",))
            mem.record_attempt(
                plan_id="p1",
                step_id="s1",
                tool_name="analyze_spreadsheet",
                error_code="SPREADSHEET_ERROR",
                category="UNKNOWN",
                root_cause="Bad XML with AIzaSySecretKey1234567890123 and MYSECRET123",
                recovery_strategy="SWITCH_ALTERNATIVE_TOOL",
                recovery_tool="read_document",
                success=True,
                duration_ms=42.0,
            )
            mem.close()

            reopened = RecoveryMemoryStore(db_path)
            try:
                events = reopened.list_recent_events()
                self.assertEqual(len(events), 1)
                self.assertNotIn("MYSECRET123", events[0]["root_cause"])
                self.assertNotIn("AIzaSySecretKey", events[0]["root_cause"])
                prefs = reopened.get_preferred_recoveries(
                    category="UNKNOWN",
                    tool_name="analyze_spreadsheet",
                    error_code="SPREADSHEET_ERROR",
                )
                self.assertEqual(prefs[0]["recovery_tool"], "read_document")
                self.assertEqual(prefs[0]["success_count"], 1)
            finally:
                reopened.close()


class TestM9OrchestratorIntegrationAndTools(unittest.IsolatedAsyncioTestCase):
    async def test_bounded_retry_alternative_tool_and_recovery_tools(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            data_csv = ws / "sales.csv"
            data_csv.write_text("Month,Total\nJan,500\n", encoding="utf-8")

            registry = create_default_registry(AurixConfig(workspace_dir=ws))
            try:
                attempts = {"timeout_calls": 0}

                async def _flaky_search(query: str, browser: str = "auto", new_tab: bool = True, *, action_id: str) -> ActionResult:
                    attempts["timeout_calls"] += 1
                    if attempts["timeout_calls"] == 1:
                        return ActionResult(
                            action_id=action_id,
                            tool_name="browser_search_google",
                            status="failed",
                            ok=False,
                            message="Timed out",
                            error_code="TOOL_TIMEOUT",
                        )
                    return ActionResult(
                        action_id=action_id,
                        tool_name="browser_search_google",
                        status="verified",
                        ok=True,
                        message=f"Found results for {query} using {browser}",
                    )

                async def _broken_sheet(path_or_query: str, folder: str = "documents", **_kw) -> ActionResult:
                    return ActionResult(
                        action_id=_kw["action_id"],
                        tool_name="analyze_spreadsheet",
                        status="failed",
                        ok=False,
                        message="Corrupt XLSX header",
                        error_code="SPREADSHEET_ERROR",
                    )

                registry.get("browser_search_google").handler = _flaky_search  # type: ignore[union-attr]
                registry.get("analyze_spreadsheet").handler = _broken_sheet  # type: ignore[union-attr]

                ctrl = TaskController(executor=ActionExecutor(workspace_dir=ws), registry=registry)
                orchestrator = OrchestrationEngine(
                    registry=registry,
                    controller=ctrl,
                    intent_analyzer=IntentAnalyzer(),
                    planner=TaskPlanner(registry),
                )
                mem = getattr(registry, "memory_manager")
                attach_recovery_tools(
                    registry,
                    orchestrator,
                    db_path=mem.db_path,
                    workspace_dir=ws,
                    audio_probe=lambda: True,
                    live_probe=lambda: True,
                )

                # 1. Bounded retry succeeds cleanly on attempt 2
                out1 = await orchestrator.handle_instruction("Search Google for robotics")
                self.assertEqual(out1.state, OrchestratorState.COMPLETED, out1.message)
                self.assertEqual(attempts["timeout_calls"], 2)

                # 2. Spreadsheet fails -> M9 switches to read_document fallback cleanly & records Recovery Memory!
                sheet_plan = ExecutionPlan(
                    plan_id="plan-sheet-recover",
                    objective="Inspect sales spreadsheet",
                    intent_category="general",
                    steps=[
                        PlanStep(
                            step_id="s1",
                            description="Analyze sales spreadsheet",
                            tool_name="analyze_spreadsheet",
                            tool_args={"path_or_query": "sales.csv", "folder": "workspace"},
                            retry_policy=RetryPolicy(max_retries=0),
                        )
                    ],
                )
                orchestrator.validator.validate(sheet_plan)
                orchestrator.context.set_plan(sheet_plan)
                out2 = await orchestrator._execute_plan_loop(sheet_plan)
                self.assertEqual(out2.state, OrchestratorState.COMPLETED, out2.message)
                self.assertIn("sales.csv", out2.message)
                self.assertIn("Month,Total", orchestrator.context.step_outputs["s1_rec1"]["text"])

                # 3. Verify M9 tools through TaskController
                h_res = await ctrl.execute_tool("get_system_health", {}, action_id="m9-h1")
                self.assertTrue(h_res.ok)
                self.assertIn(h_res.evidence["status"], {"healthy", "degraded", "critical"})

                hist_res = await ctrl.execute_tool("inspect_recovery_history", {"limit": 5}, action_id="m9-r1")
                self.assertTrue(hist_res.ok)
                self.assertGreaterEqual(hist_res.evidence["count"], 1)

                # Rollback tool confirmation gate when remove_created_outputs=True
                rb_deny = await ctrl.execute_tool("rollback_task_checkpoint", {"remove_created_outputs": True}, action_id="m9-rb0")
                self.assertEqual(rb_deny.status, "approval_required")
                rb_ok = await ctrl.execute_tool("rollback_task_checkpoint", {}, action_id="m9-rb1")
                self.assertTrue(rb_ok.ok, rb_ok.message)
            finally:
                await registry.close()

    async def test_policy_violation_never_bypassed_by_recovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            registry = create_default_registry(AurixConfig(workspace_dir=ws))
            try:
                ctrl = TaskController(executor=ActionExecutor(workspace_dir=ws), registry=registry)
                orchestrator = OrchestrationEngine(registry=registry, controller=ctrl)
                mem = getattr(registry, "memory_manager")
                attach_recovery_tools(
                    registry,
                    orchestrator,
                    db_path=mem.db_path,
                    workspace_dir=ws,
                )
                bad_plan = ExecutionPlan(
                    plan_id="plan-pol",
                    objective="Attempt unauthorized path read",
                    intent_category="general",
                    steps=[
                        PlanStep(
                            step_id="s1",
                            description="Read outside folder",
                            tool_name="read_document",
                            tool_args={"path_or_query": r"C:\Windows\System32\drivers\etc\hosts", "folder": "workspace"},
                        )
                    ],
                )
                orchestrator.validator.validate(bad_plan)
                orchestrator.context.set_plan(bad_plan)
                out = await orchestrator._execute_plan_loop(bad_plan)
                self.assertEqual(out.state, OrchestratorState.FAILED)
                self.assertIsNotNone(out.root_cause)
                self.assertEqual(out.root_cause["category"], "POLICY_VIOLATION")
                self.assertEqual(bad_plan.replan_count, 0)
            finally:
                await registry.close()


if __name__ == "__main__":
    unittest.main()
