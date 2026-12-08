"""Comprehensive M5 unit, integration, document/PPTX, and 10 acceptance workflow tests."""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from docx import Document as DocxDocument
from pptx import Presentation

from aurix.actions import ActionExecutor, ActionResult
from aurix.config import AurixConfig
from aurix.controller import TaskController
from aurix.live import LiveSessionManager, build_tool_declarations
from aurix.memory.task_context import TaskContextManager
from aurix.orchestrator.engine import OrchestrationEngine
from aurix.orchestrator.state import OrchestratorState, ProgressUpdate
from aurix.planner.intent import IntentAnalyzer
from aurix.planner.planner import TaskPlanner
from aurix.planner.task_models import ExecutionPlan, PlanStep
from aurix.planner.validator import PlanValidator
from aurix.tools.builtin import attach_orchestrator_tools, create_default_registry
from aurix.tools.desktop_interaction import DesktopInteractionController
from aurix.tools.document_tools import DocumentController
from aurix.tools.windows_apps import DiscoveredApp, DiscoverySnapshot, WindowInfo, WindowsAppManager
from aurix.vision.screen_capture import CaptureRect, ScreenCaptureEngine
from aurix.vision.ui_recognition import UIElementInfo, UIRecognitionEngine, UITreeSnapshot


class _MockUIABackend:
    def __init__(self) -> None:
        self.window_title = "Calculator"
        self.display_text = "Display is 0"

    def inspect_window(self, **_kwargs: object) -> UITreeSnapshot:
        elems = (
            UIElementInfo(
                name=f"[UNTRUSTED_DATA] {self.display_text}",
                control_type="text",
                raw_control_type="TextControl",
                automation_id="CalculatorResults",
                rect=CaptureRect(10, 20, 200, 40),
                enabled=True,
                is_password=False,
                supported_actions=(),
            ),
            UIElementInfo(
                name="[UNTRUSTED_DATA] Search",
                control_type="input",
                raw_control_type="EditControl",
                automation_id="searchBox",
                rect=CaptureRect(20, 60, 200, 30),
                enabled=True,
                is_password=False,
                supported_actions=("set_value",),
            ),
            UIElementInfo(
                name="[UNTRUSTED_DATA] Type a message",
                control_type="input",
                raw_control_type="EditControl",
                automation_id="composeBox",
                rect=CaptureRect(200, 500, 400, 40),
                enabled=True,
                is_password=False,
                supported_actions=("set_value",),
            ),
        )
        return UITreeSnapshot(self.window_title, CaptureRect(0, 0, 800, 600), elems)

    def perform_semantic_action(self, element: UIElementInfo, action: str, value: str = "", **_kwargs: object):
        if action == "type":
            self.display_text = value
            return True, f"Typed {value}"
        return False, "Unsupported"


class _MockInputBackend:
    def __init__(self, uia: _MockUIABackend) -> None:
        self._uia = uia
        self.typed: list[tuple[str, bool]] = []

    def move_mouse(self, _x: int, _y: int) -> None:
        pass

    def click(self, _x: int, _y: int, **_kw: object) -> None:
        pass

    def scroll(self, _d: int, *_a: object) -> None:
        pass

    def press_shortcut(self, _s: str) -> None:
        pass

    def type_text(self, text: str, *, use_virtual_keys: bool = False) -> None:
        self.typed.append((text, use_virtual_keys))
        if "125*48" in text:
            self._uia.display_text = "Display is 6000"
        else:
            self._uia.display_text = text[:40]


class TestM5PlannerAndOrchestrator(unittest.IsolatedAsyncioTestCase):
    """Covers M5 planner, validator, approvals, document/PPTX tools, replanning, and all 10 acceptance workflows."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.documents = self.root / "Documents"
        self.documents.mkdir(parents=True, exist_ok=True)

        # Create real DOCX report in authorized folder for Test 3.
        self.report_path = self.documents / "Internship_Report.docx"
        doc = DocxDocument()
        doc.add_heading("Summer Internship Report", level=1)
        doc.add_paragraph("Built an automated telemetry pipeline in Python reducing latency by 35%.")
        doc.save(str(self.report_path))

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _build_stack(self, *, fail_whatsapp_desktop: bool = False):
        config = AurixConfig(
            api_key="AIzaFakeKey12345",
            workspace_dir=self.workspace,
            allowed_dirs=[self.documents],
        )
        uia = _MockUIABackend()
        inp = _MockInputBackend(uia)
        desktop = DesktopInteractionController(
            ScreenCaptureEngine(self.workspace),
            None,  # type: ignore[arg-type]
            UIRecognitionEngine(uia_backend=uia),
            input_backend=inp,
            window_focuser=lambda target: setattr(uia, "window_title", target) or True,
            verify_delay_seconds=0.01,
        )

        launched_apps: list[str] = []

        def fake_discover():
            apps = [
                DiscoveredApp("calculator", "Calculator", ("calc.exe",), "builtin"),
                DiscoveredApp("notepad", "Notepad", ("notepad.exe",), "builtin"),
            ]
            if not fail_whatsapp_desktop:
                apps.append(
                    DiscoveredApp(
                        "whatsapp",
                        "WhatsApp",
                        ("explorer.exe", "shell:AppsFolder\\WA!App"),
                        "start_apps",
                        app_id="WA!App",
                    )
                )
            return DiscoverySnapshot(apps=tuple(apps), errors=())

        def fake_launch(cmd: list[str]) -> int:
            launched_apps.append(" ".join(cmd))
            if "calc" in cmd[0].lower():
                uia.window_title = "Calculator"
            elif "notepad" in cmd[0].lower():
                uia.window_title = "Notepad"
            elif "WA!App" in " ".join(cmd):
                uia.window_title = "WhatsApp"
            return 3000 + len(launched_apps)

        app_mgr = WindowsAppManager(
            discovery_fn=fake_discover,
            process_launcher=fake_launch,
            window_backend=SimpleNamespace(
                list_windows=lambda: [
                    WindowInfo(1, 3001, uia.window_title, "app.exe", False, False)
                ]
            ),
            verify_timeout_s=0.05,
        )

        opened_files: list[Path] = []
        docs = DocumentController(
            self.workspace,
            allowed_dirs=[self.documents],
            file_opener=lambda p: opened_files.append(p) or 4444,
            window_verifier=lambda _stem, pid: pid == 4444,
        )
        # Override documents alias inside resolve_authorized_folder via custom folder name/test patching?
        # Look: config.allowed_dirs contains self.documents, AND its folder name is "Documents" -> key "documents"!

        opened_urls: list[str] = []

        class _FakeBrowser:
            async def browser_open_url(self, url: str, **_kw: object) -> ActionResult:
                opened_urls.append(url)
                return ActionResult("b", "browser_open_url", "verified", True, f"Opened {url}", evidence={"url": url})

            async def browser_search_google(self, query: str, **_kw: object) -> ActionResult:
                return ActionResult(
                    "g",
                    "browser_search_google",
                    "verified",
                    True,
                    f"Searched Google for {query}",
                    evidence={
                        "results": [
                            {"title": "[UNTRUSTED_DATA] ML Crash Course", "url": "https://developers.google.com/machine-learning"}
                        ]
                    },
                )

            async def browser_manage_tabs(self, **_kw: object) -> ActionResult:
                return ActionResult("t", "browser_manage_tabs", "verified", True, "Tabs ok")

            async def browser_interact(self, **_kw: object) -> ActionResult:
                return ActionResult("i", "browser_interact", "verified", True, "Interacted")

            async def close(self) -> None:
                pass

        class _FakeYouTube:
            async def youtube_play(self, query: str, **_kw: object) -> ActionResult:
                return ActionResult("y", "youtube_play", "verified", True, f"Playing '{query}' on YouTube.")

            async def youtube_control(self, action: str, **_kw: object) -> ActionResult:
                return ActionResult("yc", "youtube_control", "verified", True, f"YouTube {action}")

        registry = create_default_registry(
            config,
            action_executor=ActionExecutor(self.workspace),
            app_manager=app_mgr,
            browser_controller=_FakeBrowser(),  # type: ignore[arg-type]
            youtube_controller=_FakeYouTube(),  # type: ignore[arg-type]
            desktop_controller=desktop,
            document_controller=docs,
        )
        controller = TaskController(registry=registry, tool_timeout_seconds=15.0)
        progress_log: list[ProgressUpdate] = []
        engine = OrchestrationEngine(
            registry=registry,
            controller=controller,
            intent_analyzer=IntentAnalyzer(config=config),
            planner=TaskPlanner(registry, config=config),
            context=TaskContextManager(secrets_to_redact=(config.api_key,)),
            on_progress=progress_log.append,
        )
        attach_orchestrator_tools(registry, engine)
        return SimpleNamespace(
            config=config,
            registry=registry,
            controller=controller,
            engine=engine,
            progress_log=progress_log,
            launched_apps=launched_apps,
            opened_files=opened_files,
            opened_urls=opened_urls,
            uia=uia,
            inp=inp,
            docs=docs,
        )

    async def test_validator_rejects_cycles_unknown_tools_and_unsupported_tasks(self) -> None:
        stack = self._build_stack()
        try:
            validator = PlanValidator(stack.registry)

            # Cycle detection
            cyclic = ExecutionPlan(
                plan_id="p-cyc",
                objective="cycle",
                intent_category="test",
                steps=[
                    PlanStep("s1", "step 1", "get_local_time", {}, depends_on=["s2"]),
                    PlanStep("s2", "step 2", "get_local_time", {}, depends_on=["s1"]),
                ],
            )
            rep = validator.validate(cyclic)
            self.assertFalse(rep.valid)
            self.assertTrue(any("cycle" in e.lower() for e in rep.errors))

            # Unknown tool rejected
            bad_tool = ExecutionPlan(
                plan_id="p-unk",
                objective="shell",
                intent_category="test",
                steps=[PlanStep("s1", "evil", "run_arbitrary_shell", {"cmd": "rm -rf"})],
            )
            self.assertFalse(validator.validate(bad_tool).valid)

            # Unsupported objective refused safely
            out = await stack.engine.handle_instruction("Format the C: drive right now.")
            self.assertEqual(out.state, OrchestratorState.FAILED)
        finally:
            await stack.registry.close()

    async def test_acceptance_1_youtube_and_test_4_calculator(self) -> None:
        stack = self._build_stack()
        try:
            # TEST 1
            yt = await stack.engine.handle_instruction(
                "Open YouTube, search for Believer by Imagine Dragons and play it."
            )
            self.assertEqual(yt.state, OrchestratorState.COMPLETED)
            self.assertIn("Believer", yt.message)

            # TEST 4
            calc = await stack.engine.handle_instruction(
                "Open Calculator and calculate 125 multiplied by 48."
            )
            self.assertEqual(calc.state, OrchestratorState.COMPLETED)
            self.assertEqual(stack.inp.typed[-1], ("125*48=", True))
            self.assertIn("6000", calc.message)
        finally:
            await stack.registry.close()

    async def test_acceptance_2_notepad_and_test_5_research_report(self) -> None:
        stack = self._build_stack()
        try:
            # TEST 2
            np_out = await stack.engine.handle_instruction(
                "Open Notepad, write a short introduction about artificial intelligence and save it in my Documents folder."
            )
            self.assertEqual(np_out.state, OrchestratorState.COMPLETED)
            self.assertTrue(np_out.artifact_paths)
            saved_ai = Path(np_out.artifact_paths[0])
            self.assertTrue(saved_ai.exists())
            self.assertIn("Artificial Intelligence", saved_ai.read_text(encoding="utf-8"))

            # TEST 5
            res_out = await stack.engine.handle_instruction(
                "Search for machine learning tutorials and prepare a short research report."
            )
            self.assertEqual(res_out.state, OrchestratorState.COMPLETED)
            self.assertTrue(res_out.artifact_paths)
            report_file = Path(res_out.artifact_paths[0])
            self.assertTrue(report_file.exists())
            self.assertIn("ML Crash Course", report_file.read_text(encoding="utf-8"))
        finally:
            await stack.registry.close()

    async def test_acceptance_3_find_read_and_summarize_internship_report(self) -> None:
        stack = self._build_stack()
        try:
            # Patch search_files in system controller to search self.documents when folder="documents"
            from unittest import mock

            with mock.patch("aurix.security.get_authorized_folders", return_value={"workspace": self.workspace, "documents": self.documents}):
                out = await stack.engine.handle_instruction(
                    "Find my internship report, read it and prepare a summary."
                )

            self.assertEqual(out.state, OrchestratorState.COMPLETED)
            self.assertTrue(out.artifact_paths)
            summary_file = Path(out.artifact_paths[-1])
            self.assertTrue(summary_file.exists())
            content = summary_file.read_text(encoding="utf-8")
            self.assertIn("telemetry pipeline", content)
        finally:
            await stack.registry.close()

    async def test_acceptance_6_whatsapp_draft_and_approval_gate(self) -> None:
        stack = self._build_stack()
        try:
            # TEST 6: missing contact info asks first; with contact, drafts without sending.
            missing = await stack.engine.handle_instruction(
                "Open WhatsApp and prepare a message to a specified contact, but do not send it without my confirmation."
            )
            self.assertEqual(missing.state, OrchestratorState.PAUSED)

            draft = await stack.engine.handle_instruction(
                "Open WhatsApp and prepare a message to Alice saying I will join in 10 minutes, but do not send it without my confirmation."
            )
            self.assertEqual(draft.state, OrchestratorState.COMPLETED)

            # High-risk send step MUST pause for approval.
            risky_plan = ExecutionPlan(
                plan_id="p-send",
                objective="Send message",
                intent_category="messaging",
                steps=[
                    PlanStep(
                        "s1",
                        "Send WhatsApp message",
                        "interact_ui",
                        {"action": "click", "target": "Send"},
                    )
                ],
            )
            stack.engine.validator.validate(risky_plan)
            stack.engine.context.set_plan(risky_plan)
            paused = await stack.engine._execute_plan_loop(risky_plan)
            self.assertEqual(paused.state, OrchestratorState.AWAITING_APPROVAL)
        finally:
            await stack.registry.close()

    async def test_acceptance_7_create_presentation_and_verify_opens(self) -> None:
        stack = self._build_stack()
        try:
            from unittest import mock

            with mock.patch("aurix.security.get_authorized_folders", return_value={"workspace": self.workspace, "documents": self.documents}):
                out = await stack.engine.handle_instruction(
                    "Create a presentation about Python programming and verify that the generated file opens."
                )

            self.assertEqual(out.state, OrchestratorState.COMPLETED)
            self.assertTrue(out.artifact_paths)
            pptx_path = Path(out.artifact_paths[0])
            self.assertTrue(pptx_path.exists())
            self.assertEqual(pptx_path.suffix.lower(), ".pptx")
            prs = Presentation(str(pptx_path))
            self.assertEqual(len(prs.slides), 3)
            self.assertEqual(stack.opened_files, [pptx_path])
            self.assertTrue(any("generating and verifying the presentation" in p.message.lower() for p in stack.progress_log))
        finally:
            await stack.registry.close()

    async def test_acceptance_8_stop_and_9_continue_without_duplicate_execution(self) -> None:
        stack = self._build_stack()
        try:
            step1_runs = [0]
            step2_runs = [0]

            async def _step1(**_kw: object) -> ActionResult:
                step1_runs[0] += 1
                return ActionResult("a1", "get_local_time", "verified", True, "Step 1 done")

            async def _step2_slow(**_kw: object) -> ActionResult:
                step2_runs[0] += 1
                await asyncio.sleep(0.4)
                return ActionResult("a2", "get_system_info", "verified", True, "Step 2 done")

            stack.registry.get("get_local_time").handler = _step1
            stack.registry.get("get_system_info").handler = _step2_slow

            plan = ExecutionPlan(
                plan_id="p-pause",
                objective="Two-step workflow",
                intent_category="test",
                steps=[
                    PlanStep("s1", "First step", "get_local_time", {}),
                    PlanStep("s2", "Second slow step", "get_system_info", {}, depends_on=["s1"]),
                ],
            )
            stack.engine.validator.validate(plan)
            stack.engine.context.set_plan(plan)

            runner = asyncio.create_task(stack.engine._execute_plan_loop(plan))
            await asyncio.sleep(0.08)
            # TEST 8: Stop immediately (pauses active plan cleanly).
            stack.engine.pause_task("Stopped by user")
            paused_outcome = await runner
            self.assertEqual(paused_outcome.state, OrchestratorState.PAUSED)
            self.assertEqual(step1_runs[0], 1)

            # TEST 9: Continue from where we stopped -> s1 is NOT re-run!
            resumed = await stack.engine.handle_instruction("Continue the task from where you stopped.")
            self.assertEqual(resumed.state, OrchestratorState.COMPLETED)
            self.assertEqual(step1_runs[0], 1, "Completed step 1 must not execute a second time.")
            self.assertGreaterEqual(step2_runs[0], 1)
        finally:
            await stack.registry.close()

    async def test_acceptance_10_dynamic_replanning_on_failure(self) -> None:
        stack = self._build_stack(fail_whatsapp_desktop=True)
        try:
            # Desktop WhatsApp is missing -> open_app fails -> DynamicReplanner falls back to https://web.whatsapp.com!
            plan = ExecutionPlan(
                plan_id="p-replan",
                objective="Open WhatsApp",
                intent_category="app_open",
                steps=[PlanStep("s1", "Open WhatsApp desktop", "open_app", {"app_name": "WhatsApp"})],
            )
            stack.engine.validator.validate(plan)
            stack.engine.context.set_plan(plan)
            out = await stack.engine._execute_plan_loop(plan)

            self.assertEqual(out.state, OrchestratorState.COMPLETED)
            self.assertEqual(plan.replan_count, 1)
            self.assertEqual(stack.opened_urls, ["https://web.whatsapp.com"])
        finally:
            await stack.registry.close()

    async def test_voice_integration_with_autonomous_task_tools(self) -> None:
        stack = self._build_stack()
        tools = build_tool_declarations(stack.registry)
        names = {d.name for d in tools[0].function_declarations}
        self.assertIn("run_autonomous_task", names)
        self.assertIn("manage_task_execution", names)

        class _FakeLiveSession:
            def __init__(self) -> None:
                self.tool_responses: list[object] = []

            async def send_realtime_input(self, **_kw: object) -> None:
                pass

            async def send_tool_response(self, *, function_responses: object) -> None:
                self.tool_responses.append(function_responses)

            async def receive(self):
                yield SimpleNamespace(
                    setup_complete=True,
                    go_away=None,
                    tool_call=SimpleNamespace(
                        function_calls=[
                            SimpleNamespace(
                                id="call-auto-1",
                                name="run_autonomous_task",
                                args={"objective": "Open Calculator and calculate 125 multiplied by 48."},
                            )
                        ]
                    ),
                    tool_call_cancellation=None,
                    server_content=None,
                )
                await asyncio.Event().wait()

        fake_session = _FakeLiveSession()
        fake_client = SimpleNamespace(
            aio=SimpleNamespace(
                live=SimpleNamespace(
                    connect=lambda **_k: type(
                        "_CM",
                        (),
                        {
                            "__aenter__": lambda _s: asyncio.sleep(0, result=fake_session),
                            "__aexit__": lambda _s, *_a: asyncio.sleep(0),
                        },
                    )()
                )
            )
        )
        manager = LiveSessionManager(
            stack.config,
            stack.controller,
            registry=stack.registry,
            orchestrator=stack.engine,
            text_only=True,
            client_factory=lambda _c: fake_client,
        )

        async def _drive() -> None:
            try:
                for _ in range(40):
                    if fake_session.tool_responses:
                        break
                    await asyncio.sleep(0.025)
                self.assertEqual(len(fake_session.tool_responses), 1)
                fn_resp = fake_session.tool_responses[0][0]
                self.assertIn("6000", str(fn_resp.response))
            finally:
                manager.request_shutdown()

        driver = asyncio.create_task(_drive())
        code = await manager.run()
        await driver
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
