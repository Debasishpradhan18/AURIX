"""Comprehensive M6 tests for long-term memory, episodic/semantic/procedural recall, privacy, planner integration, and voice tools."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import tempfile
import unittest

from aurix.actions import ActionExecutor, ActionResult
from aurix.config import AurixConfig
from aurix.controller import TaskController
from aurix.live import LiveSessionManager
from aurix.memory import MemoryManager, TaskContextManager
from aurix.orchestrator import OrchestrationEngine, OrchestratorState
from aurix.planner import IntentAnalyzer, TaskPlanner
from aurix.tools.builtin import attach_memory_tools, create_default_registry
from aurix.tools.registry import ToolParam, ToolRegistry, ToolSpec


class TestM6MemoryCore(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp.name) / "aurix_memory.db"
        self.mgr = MemoryManager(self.db_path, secrets_to_redact=("SUPERSECRETKEY123",))

    def tearDown(self) -> None:
        self.mgr.close()
        self.tmp.cleanup()

    def test_persistent_sqlite_survives_restart(self) -> None:
        r1 = self.mgr.remember("I prefer Brave browser for browsing.")
        r2 = self.mgr.remember("My preferred language is Hindi.")
        r3 = self.mgr.remember("My current project is AurixAgent", category="project")
        self.assertTrue(r1["ok"])
        self.assertTrue(r2["ok"])
        self.assertTrue(r3["ok"])

        self.mgr.close()

        restarted = MemoryManager(self.db_path)
        try:
            prefs = restarted.get_user_preferences()
            self.assertEqual(prefs["preferred_browser"], "Brave")
            self.assertEqual(prefs["preferred_language"], "Hindi")
            self.assertTrue(any("AurixAgent" in p for p in prefs["projects"]))
            listed = restarted.list_memories()
            self.assertGreaterEqual(len(listed), 3)
            for rec in listed:
                self.assertTrue(rec.memory_id.startswith("mem-"))
                self.assertTrue(rec.created_at)
                self.assertTrue(rec.updated_at)
                self.assertIn(rec.sensitivity, {"public", "internal", "sensitive"})
                self.assertIn(rec.retention_policy, {"permanent", "long_term", "90_days", "30_days", "session"})
        finally:
            restarted.close()

    def test_duplicate_and_conflict_handling(self) -> None:
        first = self.mgr.remember("I prefer Brave")
        self.assertEqual(first["action"], "created")

        dup = self.mgr.remember("I prefer Brave")
        self.assertEqual(dup["action"], "deduplicated")

        conflict = self.mgr.remember("I prefer Chrome")
        self.assertEqual(conflict["action"], "conflict_updated")
        prefs = self.mgr.get_user_preferences()
        self.assertEqual(prefs["preferred_browser"], "Chrome")
        prev = conflict["memory"]["metadata"].get("previous_values", [])
        self.assertTrue(any("Brave" in item["content"] for item in prev))

    def test_privacy_guards_block_secrets_assumptions_and_unconfirmed_sensitive(self) -> None:
        secret_res = self.mgr.remember("My API key is AIzaSyDemoSecretValue1234567890")
        self.assertFalse(secret_res["ok"])
        self.assertEqual(secret_res["error_code"], "MEMORY_SECRET_BLOCKED")

        guess_res = self.mgr.remember("I think the user probably uses Ubuntu", source="ai_inference")
        self.assertFalse(guess_res["ok"])
        self.assertEqual(guess_res["error_code"], "UNVERIFIED_ASSUMPTION_REJECTED")

        sens_unconfirmed = self.mgr.remember("My home address is 221B Baker Street", confirmed=False)
        self.assertFalse(sens_unconfirmed["ok"])
        self.assertTrue(sens_unconfirmed.get("approval_required"))

        sens_confirmed = self.mgr.remember("My home address is 221B Baker Street", confirmed=True)
        self.assertTrue(sens_confirmed["ok"])
        self.assertEqual(sens_confirmed["memory"]["sensitivity"], "sensitive")

        chatter = self.mgr.process_conversation_statement("Right now I am just opening calculator")
        self.assertFalse(chatter["ok"])
        self.assertEqual(chatter["classification"], "temporary_context")

    def test_retention_expiration_and_forget(self) -> None:
        res = self.mgr.remember("Remind me about demo day", retention_policy="30_days")
        mem_id = res["memory"]["memory_id"]
        self.assertIsNotNone(self.mgr.store.get_memory(mem_id))

        future = datetime.now(timezone.utc) + timedelta(days=35)
        expired = self.mgr.store.purge_expired(now=future)
        self.assertEqual(expired, 1)
        self.assertIsNone(self.mgr.store.get_memory(mem_id))

        # Test clear_all gate
        self.mgr.remember("User prefers dark theme")
        deny_clear = self.mgr.forget(clear_all=True, confirmed=False)
        self.assertFalse(deny_clear["ok"])
        self.assertTrue(deny_clear.get("approval_required"))

        ok_clear = self.mgr.forget(clear_all=True, confirmed=True)
        self.assertTrue(ok_clear["ok"])
        self.assertEqual(self.mgr.list_memories(), [])

    def test_episodic_timeframes_and_no_auto_resume(self) -> None:
        now = datetime(2026, 12, 8, 15, 0, tzinfo=timezone.utc)
        yesterday_iso = (now - timedelta(days=1)).isoformat()
        today_iso = (now - timedelta(hours=1)).isoformat()

        self.mgr.record_episode(
            episode_type="conversation_summary",
            title="Discussed Quantum Architecture",
            summary="Reviewed sensor calibration notes for Project Horizon.",
            project_name="Horizon",
            created_at=yesterday_iso,
        )
        ep_unfinished = self.mgr.record_episode(
            episode_type="execution_outcome",
            title="Draft ML Slides",
            summary="Generated slide outline, paused before opening PowerPoint.",
            project_name="Horizon",
            outcome_status="paused",
            unfinished_steps=["Open presentation"],
            created_at=today_iso,
        )
        self.assertFalse(ep_unfinished.metadata["auto_resume_allowed"])

        yest_hits = self.mgr.get_task_history(timeframe="yesterday", now=now)
        self.assertEqual(len(yest_hits), 1)
        self.assertIn("Quantum", yest_hits[0].title)

        today_hits = self.mgr.get_task_history(timeframe="today", now=now)
        self.assertEqual(len(today_hits), 1)
        self.assertEqual(today_hits[0].outcome_status, "paused")

        proj_hits = self.mgr.get_task_history(project_name="Horizon", now=now)
        self.assertEqual(len(proj_hits), 2)

    def test_semantic_fts5_search_bounded(self) -> None:
        for i in range(15):
            self.mgr.remember(f"Routine benchmark note #{i}", category="general")
        self.mgr.remember("User saves PowerPoint slides inside Desktop presentations folder", category="preference")

        hits = self.mgr.recall("ppt slides deck folder", limit=4)
        self.assertLessEqual(len(hits), 4)
        self.assertTrue(hits)
        self.assertIn("PowerPoint", hits[0].content)

    def test_short_term_summarization_and_references(self) -> None:
        ctx = TaskContextManager(secrets_to_redact=("SUPERSECRETKEY123",))
        for idx in range(16):
            ctx.record_turn("user", f"Turn number {idx} with SUPERSECRETKEY123")
        summary = ctx.summarize_turns()
        self.assertIn("Earlier in session:", summary)
        self.assertNotIn("SUPERSECRETKEY123", summary)
        self.assertEqual(len(ctx.recent_turns), 12)

        ctx.record_step_result(
            "s1",
            ActionResult(
                action_id="a1",
                tool_name="create_document",
                status="verified",
                ok=True,
                message="Saved",
                artifact_paths=["C:/Users/demo/Documents/report.docx"],
            ),
        )
        snap = ctx.build_context_snapshot()
        self.assertEqual(snap["referenced_objects"]["last_file"], "C:/Users/demo/Documents/report.docx")
        ctx.clear_session()
        self.assertEqual(ctx.conversation_summary, "")


class TestM6PlannerOrchestratorAndVoiceTools(unittest.IsolatedAsyncioTestCase):
    async def test_planner_applies_memory_preferences_and_records_episode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            db_path = tmp_path / "memory.db"
            mem = MemoryManager(db_path)
            try:
                mem.remember("I prefer Brave browser")
                mem.remember("Save my notes in Desktop")

                calls: list[tuple[str, dict]] = []

                async def _fake_create_ppt(title: str, slides_json: str, folder: str = "documents", open_after: bool = True, *, action_id: str) -> ActionResult:
                    calls.append(("create_presentation", {"title": title, "folder": folder}))
                    out_file = tmp_path / f"{title}.pptx"
                    out_file.write_bytes(b"pptx-demo")
                    return ActionResult(
                        action_id=action_id,
                        tool_name="create_presentation",
                        status="verified",
                        ok=True,
                        message=f"Created '{title}.pptx' in {folder}",
                        artifact_paths=[str(out_file)],
                    )

                async def _fake_google(query: str, browser: str = "auto", new_tab: bool = True, *, action_id: str) -> ActionResult:
                    calls.append(("browser_search_google", {"query": query, "browser": browser}))
                    return ActionResult(
                        action_id=action_id,
                        tool_name="browser_search_google",
                        status="verified",
                        ok=True,
                        message=f"Searched {query} in {browser}",
                        evidence={"results": [{"title": "Quantum", "url": "https://example.com"}]},
                    )

                registry = ToolRegistry()
                registry.register(
                    ToolSpec(
                        name="create_presentation",
                        description="Create presentation",
                        params=(
                            ToolParam("title", "string", "title", required=True),
                            ToolParam("slides_json", "string", "slides", required=True),
                            ToolParam("folder", "string", "folder", required=False),
                            ToolParam("open_after", "boolean", "open", required=False),
                        ),
                        handler=_fake_create_ppt,
                    )
                )
                registry.register(
                    ToolSpec(
                        name="browser_search_google",
                        description="Google search",
                        params=(
                            ToolParam("query", "string", "query", required=True),
                            ToolParam("browser", "string", "browser", required=False),
                            ToolParam("new_tab", "boolean", "tab", required=False),
                        ),
                        handler=_fake_google,
                    )
                )
                attach_memory_tools(registry, mem)

                controller = TaskController(executor=ActionExecutor(workspace_dir=tmp_path), registry=registry)
                orchestrator = OrchestrationEngine(
                    registry=registry,
                    controller=controller,
                    intent_analyzer=IntentAnalyzer(),
                    planner=TaskPlanner(registry),
                    memory_manager=mem,
                )

                outcome1 = await orchestrator.handle_instruction("Prepare a presentation about Robotics")
                self.assertEqual(outcome1.state, OrchestratorState.COMPLETED, outcome1.message)
                self.assertEqual(calls[0][1]["folder"], "desktop")

                outcome2 = await orchestrator.handle_instruction("Search Google for photonic qubits")
                self.assertEqual(outcome2.state, OrchestratorState.COMPLETED, outcome2.message)
                self.assertEqual(calls[1][1]["browser"], "brave")

                history = mem.get_task_history(limit=5)
                self.assertGreaterEqual(len(history), 2)

                # Test all 8 voice memory tools through TaskController -> ToolRegistry.validate_call -> execute
                r_rem = await controller.execute_tool("remember_information", {"content": "Favorite editor is VS Code", "category": "preferred_app"}, action_id="t1")
                self.assertTrue(r_rem.ok, r_rem.message)
                r_rec = await controller.execute_tool("recall_information", {"query": "editor VS Code"}, action_id="t2")
                self.assertTrue(r_rec.ok, r_rec.message)
                self.assertGreaterEqual(r_rec.evidence["count"], 1)
                mem_id = r_rem.evidence["memory"]["memory_id"]

                r_upd = await controller.execute_tool("update_memory", {"memory_id_or_query": mem_id, "new_content": "Favorite editor is Cursor"}, action_id="t3")
                self.assertTrue(r_upd.ok, r_upd.message)
                r_list = await controller.execute_tool("list_memories", {"limit": 10}, action_id="t4")
                self.assertTrue(r_list.ok, r_list.message)
                r_search = await controller.execute_tool("search_memory", {"query": "Robotics"}, action_id="t5")
                self.assertTrue(r_search.ok, r_search.message)
                r_hist = await controller.execute_tool("get_task_history", {"timeframe": "today"}, action_id="t6")
                self.assertTrue(r_hist.ok, r_hist.message)
                self.assertFalse(r_hist.evidence["auto_resume_allowed"])
                r_prefs = await controller.execute_tool("retrieve_user_preferences", {}, action_id="t7")
                self.assertTrue(r_prefs.ok, r_prefs.message)
                self.assertEqual(r_prefs.evidence["preferred_browser"], "Brave")
                r_forget = await controller.execute_tool("forget_information", {"memory_id": mem_id}, action_id="t8")
                self.assertTrue(r_forget.ok, r_forget.message)
            finally:
                mem.close()

    async def test_tampered_procedure_revalidated_and_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            mem = MemoryManager(tmp_path / "proc.db")
            mem.save_procedure(
                name="Unsafe shell procedure",
                trigger_summary="deploy quantum database",
                steps=[{"step_id": "s1", "description": "Run shell", "tool_name": "arbitrary_shell", "tool_args": {"cmd": "whoami"}}],
            )
            registry = create_default_registry(AurixConfig(workspace_dir=tmp_path), memory_manager=mem)
            try:
                controller = TaskController(executor=ActionExecutor(workspace_dir=tmp_path), registry=registry)
                orchestrator = OrchestrationEngine(registry=registry, controller=controller, memory_manager=mem)

                outcome = await orchestrator.handle_instruction("deploy quantum database")
                self.assertEqual(outcome.state, OrchestratorState.FAILED)
            finally:
                await registry.close()

    async def test_live_session_injects_memory_preferences_non_blocking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            cfg = AurixConfig(api_key="test-key", workspace_dir=tmp_path)
            registry = create_default_registry(cfg)
            mem = getattr(registry, "memory_manager")
            mem.remember("I prefer Brave")

            captured_configs: list[object] = []

            class _FakeSession:
                async def send_realtime_input(self, **_kwargs):
                    return None

                async def send_tool_response(self, **_kwargs):
                    return None

                async def receive(self):
                    if False:
                        yield None

            class _FakeCtx:
                async def __aenter__(self):
                    return _FakeSession()

                async def __aexit__(self, *_args):
                    return False

            class _FakeClient:
                def __init__(self) -> None:
                    self.aio = type(
                        "Aio",
                        (),
                        {
                            "live": type(
                                "Live",
                                (),
                                {
                                    "connect": lambda _self, model, config: (
                                        captured_configs.append(config) or _FakeCtx()
                                    )
                                },
                            )()
                        },
                    )()

            controller = TaskController(executor=ActionExecutor(workspace_dir=tmp_path), registry=registry)
            mgr = LiveSessionManager(
                cfg,
                controller,
                registry=registry,
                memory_manager=mem,
                text_only=True,
                client_factory=lambda _c: _FakeClient(),
            )
            await mgr.run_once()

            # Direct Gemini Live tool completion should also persist into episodic history
            res = await controller.execute_tool("get_local_time", {}, action_id="live-time-1")
            await mgr._record_direct_tool_episode("get_local_time", {}, res)
            ep_list = mem.get_task_history(timeframe="today")
            self.assertTrue(any("get_local_time" in ep.title for ep in ep_list))

            # Local-timezone (IST +05:30) 'yesterday' query boundary check
            ist = timezone(timedelta(hours=5, minutes=30))
            mem.record_episode(
                episode_type="completed_task",
                title="Late IST task",
                summary="Opened YouTube in evening",
                created_at="2026-12-08T22:00:00+05:30",
            )
            ist_now = datetime(2026, 12, 9, 7, 29, tzinfo=ist)
            yest = mem.get_task_history(timeframe="yesterday", now=ist_now)
            self.assertTrue(any(ep.title == "Late IST task" for ep in yest))

            await registry.close()
            self.assertEqual(len(captured_configs), 1)
            sys_instr = getattr(captured_configs[0], "system_instruction", "")
            self.assertIn("preferred_browser=Brave", sys_instr)


if __name__ == "__main__":
    unittest.main()
