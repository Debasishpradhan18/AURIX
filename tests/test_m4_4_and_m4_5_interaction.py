"""Tests for M4.4 & M4.5 Desktop Interaction, Observe-Act-Verify loop, security gates, and cancellation."""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
import unittest

from aurix.actions import ActionResult
from aurix.config import AurixConfig
from aurix.tools.desktop_interaction import DesktopInteractionController, normalize_shortcut
from aurix.security import PolicyError
from aurix.vision.screen_capture import CaptureRect, ScreenCaptureEngine
from aurix.vision.ui_recognition import UIElementInfo, UIRecognitionEngine, UITreeSnapshot


class _FakeUIABackend:
    def __init__(self, snapshots: list[UITreeSnapshot], *, semantic_ok: bool = True) -> None:
        self.snapshots = list(snapshots)
        self.semantic_ok = semantic_ok
        self.semantic_calls: list[tuple[str, str, str]] = []

    def inspect_window(self, **_kwargs: object) -> UITreeSnapshot:
        if len(self.snapshots) > 1:
            return self.snapshots.pop(0)
        return self.snapshots[0]

    def perform_semantic_action(self, element: UIElementInfo, action: str, value: str = "", **_kwargs: object):
        self.semantic_calls.append((element.name, action, value))
        if self.semantic_ok:
            return True, "Invoked"
        return False, "Unsupported"


class _FakeInputBackend:
    def __init__(self) -> None:
        self.clicks: list[tuple[int, int, str, bool]] = []
        self.typed: list[str] = []
        self.shortcuts: list[str] = []
        self.scrolls: list[int] = []
        self.moves: list[tuple[int, int]] = []

    def move_mouse(self, x: int, y: int) -> None:
        self.moves.append((x, y))

    def click(self, x: int, y: int, *, button: str = "left", double: bool = False) -> None:
        self.clicks.append((x, y, button, double))

    def scroll(self, delta_y: int, _x: int | None = None, _y: int | None = None) -> None:
        self.scrolls.append(delta_y)

    def type_text(self, text: str, *, use_virtual_keys: bool = False) -> None:
        self.typed.append((text, use_virtual_keys))

    def press_shortcut(self, shortcut: str) -> None:
        self.shortcuts.append(shortcut)


class TestM44AndM45DesktopInteraction(unittest.IsolatedAsyncioTestCase):
    """Tests for M4.4 & M4.5 desktop interaction and Observe-Act-Verify verification."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name) / "workspace"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_shortcut_allowlist_blocks_dangerous_keys(self) -> None:
        self.assertEqual(normalize_shortcut("Ctrl + C"), "ctrl+c")
        self.assertEqual(normalize_shortcut("Return"), "enter")
        for bad in ("win+r", "ctrl+alt+del", "ctrl+shift+esc"):
            with self.assertRaises(PolicyError):
                normalize_shortcut(bad)

    async def test_observe_act_verify_calculator_click_and_notepad_typing(self) -> None:
        btn_two = UIElementInfo(
            name="[UNTRUSTED_DATA] Two",
            control_type="button",
            raw_control_type="ButtonControl",
            automation_id="num2Button",
            rect=CaptureRect(100, 200, 40, 40),
            enabled=True,
            is_password=False,
            supported_actions=("invoke",),
        )
        display_before = UIElementInfo(
            name="[UNTRUSTED_DATA] Display is 0",
            control_type="text",
            raw_control_type="TextControl",
            automation_id="CalculatorResults",
            rect=CaptureRect(20, 40, 200, 40),
            enabled=True,
            is_password=False,
            supported_actions=(),
        )
        display_after = UIElementInfo(
            name="[UNTRUSTED_DATA] Display is 2",
            control_type="text",
            raw_control_type="TextControl",
            automation_id="CalculatorResults",
            rect=CaptureRect(20, 40, 200, 40),
            enabled=True,
            is_password=False,
            supported_actions=(),
        )

        uia = _FakeUIABackend(
            [
                UITreeSnapshot("Calculator", CaptureRect(0, 0, 320, 500), (btn_two, display_before)),
                UITreeSnapshot("Calculator", CaptureRect(0, 0, 320, 500), (btn_two, display_after)),
            ],
            semantic_ok=True,
        )
        inp = _FakeInputBackend()
        ctrl = DesktopInteractionController(
            ScreenCaptureEngine(self.workspace),
            None,  # type: ignore[arg-type]
            UIRecognitionEngine(uia_backend=uia),
            input_backend=inp,
            verify_delay_seconds=0.05,
        )

        res = await ctrl.interact_ui("click", target="Two", expected_window="Calculator", action_id="m4-1")
        self.assertEqual(res.status, "verified")
        self.assertTrue(res.ok)
        self.assertEqual(uia.semantic_calls[0][1], "click")
        self.assertEqual(len(inp.clicks), 0)  # Used UIA semantic InvokePattern before mouse fallback!

    async def test_coordinate_fallback_scroll_window_mismatch_and_confirmation_gates(self) -> None:
        popup_close = UIElementInfo(
            name="[UNTRUSTED_DATA] Close",
            control_type="button",
            raw_control_type="ButtonControl",
            automation_id="closePopup",
            rect=CaptureRect(500, 120, 24, 24),
            enabled=True,
            is_password=False,
            supported_actions=("click",),
        )
        send_btn = UIElementInfo(
            name="[UNTRUSTED_DATA] Send Message",
            control_type="button",
            raw_control_type="ButtonControl",
            automation_id="sendBtn",
            rect=CaptureRect(700, 600, 60, 40),
            enabled=True,
            is_password=False,
            supported_actions=("invoke",),
        )
        uia = _FakeUIABackend(
            [
                UITreeSnapshot("WhatsApp", CaptureRect(0, 0, 900, 700), (popup_close, send_btn)),  # mismatch pre_snap
                UITreeSnapshot("WhatsApp", CaptureRect(0, 0, 900, 700), (popup_close, send_btn)),  # close pre_snap
                UITreeSnapshot("WhatsApp", CaptureRect(0, 0, 900, 700), (send_btn,)),               # close post_snap
            ],
            semantic_ok=False,
        )
        inp = _FakeInputBackend()
        ctrl = DesktopInteractionController(
            ScreenCaptureEngine(self.workspace),
            None,  # type: ignore[arg-type]
            UIRecognitionEngine(uia_backend=uia),
            input_backend=inp,
            verify_delay_seconds=0.05,
        )

        # 1. Window mismatch refuses interaction safely.
        mismatch = await ctrl.interact_ui(
            "click", target="Close", expected_window="Notepad", action_id="m4-mis"
        )
        self.assertEqual(mismatch.status, "failed")
        self.assertEqual(mismatch.error_code, "WINDOW_MISMATCH")

        # 2. Sensitive target ("Send Message") requires confirmation!
        send_req = await ctrl.interact_ui("click", target="Send Message", action_id="m4-send")
        self.assertEqual(send_req.status, "approval_required")

        # 3. Safe popup close falls back to mouse click at center (512, 132) and verifies popup disappeared!
        closed = await ctrl.interact_ui("click", target="Close", action_id="m4-close")
        self.assertEqual(closed.status, "verified")
        self.assertEqual(inp.clicks[0], (512, 132, "left", False))

        # 4. Prepare message typing (no send) & scroll work cleanly.
        typed = await ctrl.interact_ui("type", value="Hello from AURIX", action_id="m4-type")
        self.assertTrue(typed.ok)
        self.assertEqual(inp.typed, [("Hello from AURIX", False)])

        scrolled = await ctrl.interact_ui("scroll", delta_y=-480, action_id="m4-scroll")
        self.assertTrue(scrolled.ok)
        self.assertEqual(inp.scrolls, [-480])

    async def test_calculator_auto_focus_virtual_keys_and_observed_display_result(self) -> None:
        disp_before = UIElementInfo(
            name="[UNTRUSTED_DATA] Display is 0",
            control_type="text",
            raw_control_type="TextControl",
            automation_id="CalculatorResults",
            rect=CaptureRect(20, 40, 200, 40),
            enabled=True,
            is_password=False,
            supported_actions=(),
        )
        disp_after = UIElementInfo(
            name="[UNTRUSTED_DATA] Display is 120",
            control_type="text",
            raw_control_type="TextControl",
            automation_id="CalculatorResults",
            rect=CaptureRect(20, 40, 200, 40),
            enabled=True,
            is_password=False,
            supported_actions=(),
        )

        # Start on Terminal, then window_focuser switches focus to Calculator.
        uia = _FakeUIABackend(
            [
                UITreeSnapshot("Windows Terminal", CaptureRect(0, 0, 800, 600), ()),
                UITreeSnapshot("Calculator", CaptureRect(0, 0, 320, 500), (disp_before,)),
                UITreeSnapshot("Calculator", CaptureRect(0, 0, 320, 500), (disp_after,)),
            ]
        )
        inp = _FakeInputBackend()
        focused: list[str] = []
        ctrl = DesktopInteractionController(
            ScreenCaptureEngine(self.workspace),
            None,  # type: ignore[arg-type]
            UIRecognitionEngine(uia_backend=uia),
            input_backend=inp,
            window_focuser=lambda target: focused.append(target) or True,
            verify_delay_seconds=0.02,
        )

        res = await ctrl.interact_ui(
            "type",
            value="12*10=",
            expected_window="Calculator",
            action_id="calc-12x10",
        )
        self.assertEqual(focused, ["Calculator"])
        self.assertEqual(res.status, "verified")
        self.assertEqual(inp.typed, [("12*10=", True)])
        self.assertIn("Display is 120", res.message)
        self.assertIn("Display is 120", res.evidence["observed_changes"])


if __name__ == "__main__":
    unittest.main()
