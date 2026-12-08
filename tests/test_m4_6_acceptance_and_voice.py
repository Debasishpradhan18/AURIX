"""End-to-end mocked voice & tool integration tests for the 10 M4 acceptance scenarios."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from aurix.actions import ActionExecutor
from aurix.config import AurixConfig
from aurix.controller import TaskController
from aurix.live import LiveSessionManager, build_tool_declarations
from aurix.tools.builtin import create_default_registry
from aurix.tools.desktop_interaction import DesktopInteractionController
from aurix.tools.windows_apps import DiscoveredApp, DiscoverySnapshot, WindowInfo, WindowsAppManager
from aurix.vision.analyzer import VisualAnalyzer
from aurix.vision.screen_capture import CaptureRect, ScreenCaptureEngine
from aurix.vision.ui_recognition import UIElementInfo, UIRecognitionEngine, UITreeSnapshot


class _MockMSSImage:
    def __init__(self, width: int, height: int) -> None:
        self.size = (width, height)
        self.bgra = bytes([40, 40, 40, 255]) * (width * height)


class _MockMSS:
    monitors = [
        {"left": 0, "top": 0, "width": 1920, "height": 1080},
        {"left": 0, "top": 0, "width": 1920, "height": 1080},
    ]

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return None

    def grab(self, rect):
        return _MockMSSImage(rect["width"], rect["height"])


class _MockUIABackend:
    def __init__(self, snapshot: UITreeSnapshot) -> None:
        self.snapshot = snapshot
        self.actions: list[tuple[str, str, str]] = []

    def inspect_window(self, **_kwargs: object) -> UITreeSnapshot:
        return self.snapshot

    def perform_semantic_action(self, element: UIElementInfo, action: str, value: str = "", **_kwargs: object):
        self.actions.append((element.name, action, value))
        if action == "type":
            updated = [
                UIElementInfo(
                    e.name,
                    e.control_type,
                    e.raw_control_type,
                    e.automation_id,
                    e.rect,
                    e.enabled,
                    e.is_password,
                    e.supported_actions,
                    e.source,
                    e.confidence,
                    value_preview=f"[UNTRUSTED_DATA] {value}" if e.automation_id == element.automation_id else e.value_preview,
                )
                for e in self.snapshot.elements
            ]
            self.snapshot = UITreeSnapshot(self.snapshot.window_title, self.snapshot.window_rect, tuple(updated))
        elif "close" in element.name.lower():
            remaining = tuple(e for e in self.snapshot.elements if e.automation_id != element.automation_id)
            self.snapshot = UITreeSnapshot(self.snapshot.window_title, self.snapshot.window_rect, remaining)
        else:
            # Simulate Calculator display update or button invocation state update.
            updated = list(self.snapshot.elements) + [
                UIElementInfo("[UNTRUSTED_DATA] Updated", "text", "TextControl", "updated", CaptureRect(0, 0, 10, 10), True, False, ())
            ]
            self.snapshot = UITreeSnapshot(self.snapshot.window_title, self.snapshot.window_rect, tuple(updated))
        return True, "Done"


class _MockInputBackend:
    def __init__(self) -> None:
        self.clicks: list[tuple[int, int, str, bool]] = []
        self.typed: list[str] = []
        self.shortcuts: list[str] = []
        self.scrolls: list[int] = []

    def move_mouse(self, _x: int, _y: int) -> None:
        pass

    def click(self, x: int, y: int, *, button: str = "left", double: bool = False) -> None:
        self.clicks.append((x, y, button, double))

    def scroll(self, delta_y: int, _x: int | None = None, _y: int | None = None) -> None:
        self.scrolls.append(delta_y)

    def type_text(self, text: str) -> None:
        self.typed.append(text)

    def press_shortcut(self, shortcut: str) -> None:
        self.shortcuts.append(shortcut)


class TestM46AcceptanceAndVoiceIntegration(unittest.IsolatedAsyncioTestCase):
    """Verifies all 19 Gemini Live tools and the 10 M4 acceptance scenarios with mocks."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name) / "workspace"
        self.workspace.mkdir(parents=True, exist_ok=True)

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _build_m4_stack(self):
        config = AurixConfig(
            api_key="AIzaFakeKey12345",
            vision_model="gemini-2.5-flash",
            workspace_dir=self.workspace,
        )
        capture_engine = ScreenCaptureEngine(
            self.workspace,
            mss_factory=lambda: _MockMSS(),
            active_window_fn=lambda: (CaptureRect(0, 0, 1200, 800), "Windows Terminal", "WindowsTerminal.exe"),
        )

        vision_payload = {
            "summary": "Windows Terminal showing SyntaxError on line 4.",
            "active_app": "Windows Terminal",
            "visible_text_excerpt": "SyntaxError: invalid syntax",
            "errors_detected": ["SyntaxError: invalid syntax"],
            "dialogs_or_popups": ["Update Available"],
            "elements": [
                {"name": "Close", "element_type": "button", "x_norm": 800, "y_norm": 100, "confidence": 0.95, "actionable": True}
            ],
            "uncertainties": [],
        }

        class _FakeModels:
            async def generate_content(self, **_kwargs: object):
                return SimpleNamespace(text=json.dumps(vision_payload), parsed=None)

        fake_vision_client = SimpleNamespace(aio=SimpleNamespace(models=_FakeModels()))
        analyzer = VisualAnalyzer(config, client_factory=lambda _cfg: fake_vision_client)

        uia_snap = UITreeSnapshot(
            window_title="WhatsApp",
            window_rect=CaptureRect(0, 0, 1200, 800),
            elements=(
                UIElementInfo("[UNTRUSTED_DATA] Search or start new chat", "input", "EditControl", "searchBox", CaptureRect(40, 80, 260, 36), True, False, ("set_value",)),
                UIElementInfo("[UNTRUSTED_DATA] Type a message", "input", "EditControl", "msgBox", CaptureRect(350, 720, 600, 40), True, False, ("set_value",)),
                UIElementInfo("[UNTRUSTED_DATA] Send", "button", "ButtonControl", "sendBtn", CaptureRect(960, 720, 40, 40), True, False, ("invoke",)),
                UIElementInfo("[UNTRUSTED_DATA] Two", "button", "ButtonControl", "num2Button", CaptureRect(100, 300, 40, 40), True, False, ("invoke",)),
                UIElementInfo("[UNTRUSTED_DATA] Text Editor", "input", "EditControl", "editor", CaptureRect(20, 60, 700, 500), True, False, ("set_value",)),
                UIElementInfo("[UNTRUSTED_DATA] Close Popup", "button", "ButtonControl", "closePopup", CaptureRect(800, 100, 30, 30), True, False, ("invoke",)),
            ),
        )
        uia = _MockUIABackend(uia_snap)
        inp = _MockInputBackend()
        ui_rec = UIRecognitionEngine(uia_backend=uia, visual_analyzer=analyzer)
        desktop = DesktopInteractionController(
            capture_engine,
            analyzer,
            ui_rec,
            input_backend=inp,
            verify_delay_seconds=0.02,
        )

        win_backend = SimpleNamespace(
            list_windows=lambda: [
                WindowInfo(101, 1001, "Calculator", "ApplicationFrameHost.exe", False, False),
                WindowInfo(102, 1002, "Notepad", "notepad.exe", False, False),
                WindowInfo(103, 1003, "WhatsApp", "WhatsApp.exe", False, False),
            ]
        )
        apps = WindowsAppManager(
            discovery_fn=lambda: DiscoverySnapshot(
                apps=(
                    DiscoveredApp("calculator", "Calculator", ("calc.exe",), "builtin"),
                    DiscoveredApp("notepad", "Notepad", ("notepad.exe",), "builtin"),
                    DiscoveredApp("whatsapp", "WhatsApp", ("explorer.exe", "shell:AppsFolder\\WA!App"), "start_apps", app_id="WA!App"),
                ),
                errors=(),
            ),
            process_launcher=lambda _cmd: 1001,
            window_backend=win_backend,
            verify_timeout_s=0.05,
        )

        # Fake YouTube controller verifying second video selection.
        class _FakeYT:
            async def youtube_play(self, query: str, result_index: int = 1, browser: str = "auto", *, action_id: str):
                from aurix.actions import ActionResult
                return ActionResult(
                    action_id=action_id,
                    tool_name="youtube_play",
                    status="verified",
                    ok=True,
                    message=f"Playing result #{result_index} for '{query}' in {browser}.",
                    evidence={"query": query, "result_index": result_index},
                )

            async def youtube_control(self, action: str, value: int | None = None, *, action_id: str):
                from aurix.actions import ActionResult
                _ = value
                return ActionResult(action_id=action_id, tool_name="youtube_control", status="verified", ok=True, message=f"YouTube {action}")

        registry = create_default_registry(
            config,
            action_executor=ActionExecutor(self.workspace),
            app_manager=apps,
            youtube_controller=_FakeYT(),  # type: ignore[arg-type]
            desktop_controller=desktop,
        )
        controller = TaskController(registry=registry, tool_timeout_seconds=10.0)
        return config, registry, controller, uia, inp

    async def test_all_19_tools_registered_for_gemini_live(self) -> None:
        _cfg, registry, _ctrl, _uia, _inp = self._build_m4_stack()
        try:
            tools = build_tool_declarations(registry)
            names = {d.name for d in tools[0].function_declarations}
            self.assertGreaterEqual(len(names), 19)
            self.assertTrue({"inspect_screen", "inspect_ui_elements", "interact_ui"}.issubset(names))
        finally:
            await registry.close()

    async def test_m4_acceptance_scenarios_1_through_9(self) -> None:
        _cfg, registry, ctrl, uia, inp = self._build_m4_stack()
        try:
            # 1 & 2. Screen description & terminal error reading (permission gated first)
            denied = await ctrl.execute_tool("inspect_screen", {"mode": "active_window"}, action_id="t1")
            self.assertEqual(denied.status, "approval_required")

            described = await ctrl.execute_tool(
                "inspect_screen",
                {"mode": "active_window", "question": "Read the error displayed in the terminal.", "confirmed": True},
                action_id="t2",
            )
            self.assertEqual(described.status, "verified")
            self.assertIn("SyntaxError", described.evidence["visual"]["errors_detected"][0])

            # 3. Calculator + UI interaction
            calc = await ctrl.execute_tool("open_app", {"app_name": "Calculator"}, action_id="t3")
            self.assertEqual(calc.status, "verified")
            uia.snapshot = UITreeSnapshot("Calculator", CaptureRect(0, 0, 400, 600), uia.snapshot.elements)
            click_2 = await ctrl.execute_tool("interact_ui", {"action": "click", "target": "Two", "expected_window": "Calculator"}, action_id="t3b")
            self.assertEqual(click_2.status, "verified")

            # 4. Notepad + type paragraph
            notepad = await ctrl.execute_tool("open_app", {"app_name": "Notepad"}, action_id="t4")
            self.assertEqual(notepad.status, "verified")
            uia.snapshot = UITreeSnapshot("Notepad", CaptureRect(0, 0, 800, 600), uia.snapshot.elements)
            typed_np = await ctrl.execute_tool("interact_ui", {"action": "type", "target": "Text Editor", "value": "AURIX automates desktop workflows safely."}, action_id="t4b")
            self.assertEqual(typed_np.status, "verified")

            # 5. YouTube second video
            yt2 = await ctrl.execute_tool("youtube_play", {"query": "Python tutorial", "result_index": 2}, action_id="t5")
            self.assertEqual(yt2.status, "verified")
            self.assertEqual(yt2.evidence["result_index"], 2)

            # 6 & 7. Open WhatsApp, search contact, prepare message WITHOUT auto-sending
            wa = await ctrl.execute_tool("open_app", {"app_name": "WhatsApp"}, action_id="t6")
            self.assertEqual(wa.status, "verified")
            uia.snapshot = UITreeSnapshot("WhatsApp", CaptureRect(0, 0, 1200, 800), uia.snapshot.elements)
            wa_search = await ctrl.execute_tool("interact_ui", {"action": "type", "target": "Search or start new chat", "value": "Alice"}, action_id="t6b")
            self.assertEqual(wa_search.status, "verified")
            wa_draft = await ctrl.execute_tool("interact_ui", {"action": "type", "target": "Type a message", "value": "Hey Alice, running 5 mins late."}, action_id="t7")
            self.assertEqual(wa_draft.status, "verified")
            # Attempting to click Send without confirmation must pause for approval!
            wa_send_blocked = await ctrl.execute_tool("interact_ui", {"action": "click", "target": "Send"}, action_id="t7b")
            self.assertEqual(wa_send_blocked.status, "approval_required")

            # 8. Scroll down
            scrolled = await ctrl.execute_tool("interact_ui", {"action": "scroll", "delta_y": -360}, action_id="t8")
            self.assertTrue(scrolled.ok)
            self.assertEqual(inp.scrolls[-1], -360)

            # 9. Identify and close a safe popup
            closed = await ctrl.execute_tool("interact_ui", {"action": "click", "target": "Close Popup"}, action_id="t9")
            self.assertEqual(closed.status, "verified")
            self.assertIn("closed", closed.message.lower())
        finally:
            await registry.close()

    async def test_m4_acceptance_10_stop_ongoing_interaction_via_voice_manager(self) -> None:
        cfg, registry, ctrl, _uia, _inp = self._build_m4_stack()

        async def _slow_interact(**_kwargs: object):
            await asyncio.sleep(2.0)
            return None  # pragma: no cover

        registry.get("interact_ui").handler = _slow_interact

        class _FakeSession:
            async def send_realtime_input(self, **_kwargs: object) -> None:
                pass

            async def send_tool_response(self, *, function_responses: object) -> None:
                pass

            async def receive(self):
                yield SimpleNamespace(
                    setup_complete=True,
                    go_away=None,
                    tool_call=SimpleNamespace(
                        function_calls=[
                            SimpleNamespace(
                                id="call-ui-stop",
                                name="interact_ui",
                                args={"action": "click", "target": "Two"},
                            )
                        ]
                    ),
                    tool_call_cancellation=None,
                    server_content=None,
                )
                await asyncio.Event().wait()

        fake_client = SimpleNamespace(
            aio=SimpleNamespace(
                live=SimpleNamespace(
                    connect=lambda **_k: type(
                        "_CM",
                        (),
                        {
                            "__aenter__": lambda _s: asyncio.sleep(0, result=_FakeSession()),
                            "__aexit__": lambda _s, *_a: asyncio.sleep(0),
                        },
                    )()
                )
            )
        )
        manager = LiveSessionManager(
            cfg,
            ctrl,
            registry=registry,
            text_only=True,
            client_factory=lambda _c: fake_client,
        )

        async def _stop_soon() -> None:
            try:
                await asyncio.sleep(0.12)
                manager.emergency_stop()
                await asyncio.sleep(0.05)
                self.assertEqual(ctrl.history[-1].status, "cancelled")
            finally:
                manager.request_shutdown()

        driver = asyncio.create_task(_stop_soon())
        exit_code = await manager.run()
        await driver
        self.assertEqual(exit_code, 0)


if __name__ == "__main__":
    unittest.main()
