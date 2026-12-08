"""Tests for M4.3 Windows UI Automation recognition, password privacy, semantic matching, and visual fallback."""

from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest

from aurix.vision.analyzer import VisualAnalysisResult, VisualElement
from aurix.vision.screen_capture import CaptureRect, CapturedScreen
from aurix.vision.ui_recognition import (
    UIElementInfo,
    UIRecognitionEngine,
    UITreeSnapshot,
    Win32UIABackend,
    match_ui_element,
)


class _FakeUIABackend:
    def __init__(self, snapshot: UITreeSnapshot) -> None:
        self._snapshot = snapshot

    def inspect_window(self, **_kwargs: object) -> UITreeSnapshot:
        return self._snapshot


class _FakeVisualAnalyzer:
    async def analyze(self, _screen: CapturedScreen, **_kwargs: object) -> VisualAnalysisResult:
        return VisualAnalysisResult(
            summary="Canvas app showing a Submit Feedback button.",
            active_app="CustomCanvasApp",
            visible_text_excerpt="[UNTRUSTED_DATA] Submit Feedback",
            elements=[
                VisualElement(
                    name="[UNTRUSTED_DATA] Submit Feedback",
                    element_type="button",
                    image_x=400,
                    image_y=300,
                    screen_x=800,
                    screen_y=600,
                    confidence=0.91,
                    actionable=True,
                )
            ],
            model="gemini-2.5-flash",
        )


class TestM43UIRecognition(unittest.IsolatedAsyncioTestCase):
    """M4.3 verification tests."""

    def test_semantic_matching_and_password_privacy_redaction(self) -> None:
        elements = [
            UIElementInfo(
                name="[UNTRUSTED_DATA] Password",
                control_type="input",
                raw_control_type="EditControl",
                automation_id="pwdField",
                rect=CaptureRect(100, 200, 220, 32),
                enabled=True,
                is_password=True,
                supported_actions=("set_value",),
                value_preview="[REDACTED_SECRET]",
            ),
            UIElementInfo(
                name="[UNTRUSTED_DATA] Multiply",
                control_type="button",
                raw_control_type="ButtonControl",
                automation_id="multiplyButton",
                rect=CaptureRect(300, 400, 60, 48),
                enabled=True,
                is_password=False,
                supported_actions=("invoke",),
            ),
            UIElementInfo(
                name="[UNTRUSTED_DATA] Text Editor",
                control_type="input",
                raw_control_type="EditControl",
                automation_id="editor",
                rect=CaptureRect(50, 80, 600, 400),
                enabled=True,
                is_password=False,
                supported_actions=("set_value",),
            ),
        ]

        best_btn, _ = match_ui_element("Multiply", elements, element_type="button")
        self.assertIsNotNone(best_btn)
        assert best_btn is not None
        self.assertEqual((best_btn.center_x, best_btn.center_y), (330, 424))

        # Fuzzy match on button name
        fuzzy_btn, _ = match_ui_element("Multipyl", elements)
        self.assertIsNotNone(fuzzy_btn)
        assert fuzzy_btn is not None
        self.assertEqual(fuzzy_btn.automation_id, "multiplyButton")

        # Password field preview must remain redacted
        pwd_el, _ = match_ui_element("Password", elements)
        self.assertIsNotNone(pwd_el)
        assert pwd_el is not None
        self.assertTrue(pwd_el.is_password)
        self.assertEqual(pwd_el.value_preview, "[REDACTED_SECRET]")

    async def test_uia_primary_and_visual_fallback(self) -> None:
        uia_snap = UITreeSnapshot(
            window_title="Calculator",
            window_rect=CaptureRect(0, 0, 400, 600),
            elements=(
                UIElementInfo(
                    name="[UNTRUSTED_DATA] Five",
                    control_type="button",
                    raw_control_type="ButtonControl",
                    automation_id="num5Button",
                    rect=CaptureRect(100, 300, 50, 50),
                    enabled=True,
                    is_password=False,
                    supported_actions=("invoke",),
                ),
            ),
        )
        engine = UIRecognitionEngine(
            uia_backend=_FakeUIABackend(uia_snap),
            visual_analyzer=_FakeVisualAnalyzer(),  # type: ignore[arg-type]
        )

        # 1. Found in UIA -> source == "uia", visual analyzer not called
        found_uia, _, _, vis1 = await engine.find_element("Five", element_type="button")
        self.assertIsNotNone(found_uia)
        assert found_uia is not None
        self.assertEqual(found_uia.source, "uia")
        self.assertIsNone(vis1)

        # 2. Missing from UIA -> falls back to visual recognition when screen provided
        screen = CapturedScreen(
            image_bytes=b"JPEG",
            mime_type="image/jpeg",
            width=800,
            height=600,
            original_width=1600,
            original_height=1200,
            scale_x=2.0,
            scale_y=2.0,
            capture_rect=CaptureRect(0, 0, 1600, 1200),
            mode="active_window",
        )
        found_vis, _, _, vis2 = await engine.find_element("Submit Feedback", screen=screen)
        self.assertIsNotNone(found_vis)
        assert found_vis is not None
        self.assertEqual(found_vis.source, "vision")
        self.assertEqual((found_vis.center_x, found_vis.center_y), (800, 600))
        self.assertIsNotNone(vis2)

    def test_real_windows_uia_backend_inspects_foreground_safely(self) -> None:
        if os.name != "nt":  # pragma: no cover
            self.skipTest("Windows-specific UIA test")
        backend = Win32UIABackend()
        snap = backend.inspect_window(max_elements=15, max_depth=3, max_visited=80)
        # In restricted/headless sessions COM may report uia_available=False with an error string;
        # either way it must return a clean UITreeSnapshot without raising.
        self.assertIsInstance(snap, UITreeSnapshot)
        self.assertIsInstance(snap.elements, tuple)


if __name__ == "__main__":
    unittest.main()
