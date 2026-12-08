"""Tests for M4.2 AI Visual Understanding (structured schema, coordinate mapping, privacy scrubbing, uncertainty)."""

from __future__ import annotations

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from aurix.config import AurixConfig
from aurix.vision.analyzer import VisualAnalyzer
from aurix.vision.screen_capture import CaptureRect, CapturedScreen


class TestM42VisualAnalyzer(unittest.IsolatedAsyncioTestCase):
    """Offline tests for multimodal visual analysis with mocked Gemini client."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name) / "workspace"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    async def test_structured_visual_analysis_maps_coords_and_scrubs_secrets(self) -> None:
        fake_secret = "AIzaTestApiKeyValue999999999"
        config = AurixConfig(
            api_key=fake_secret,
            vision_model="gemini-2.5-flash",
            workspace_dir=self.workspace,
        )
        screen = CapturedScreen(
            image_bytes=b"\xff\xd8\xff\xe0FAKEJPEG",
            mime_type="image/jpeg",
            width=1000,
            height=500,
            original_width=2000,
            original_height=1000,
            scale_x=2.0,
            scale_y=2.0,
            capture_rect=CaptureRect(-1920, 100, 2000, 1000),
            mode="active_window",
            window_title="Terminal",
            process_name="WindowsTerminal.exe",
        )

        payload = {
            "summary": "A terminal window showing a Python ImportError and a Retry button.",
            "active_app": "Windows Terminal",
            "visible_text_excerpt": f"ModuleNotFoundError: No module named foo; password=MySecret123; key={fake_secret}",
            "errors_detected": ["ModuleNotFoundError: No module named foo"],
            "dialogs_or_popups": [],
            "elements": [
                {
                    "name": "Close Tab",
                    "element_type": "button",
                    "x_norm": 500,
                    "y_norm": 200,
                    "confidence": 0.94,
                    "actionable": True,
                }
            ],
            "uncertainties": ["Bottom status bar text is partially cropped."],
        }

        captured_calls: list[dict[str, object]] = []

        class _FakeModels:
            async def generate_content(self, **kwargs: object):
                captured_calls.append(kwargs)
                return SimpleNamespace(text=json.dumps(payload), parsed=None)

        fake_client = SimpleNamespace(aio=SimpleNamespace(models=_FakeModels()))
        analyzer = VisualAnalyzer(config, client_factory=lambda _cfg: fake_client)

        result = await analyzer.analyze(screen, question="Read the error displayed in the terminal.")
        self.assertEqual(result.model, "gemini-2.5-flash")
        self.assertEqual(captured_calls[0]["model"], "gemini-2.5-flash")
        self.assertEqual(result.errors_detected[0], "[UNTRUSTED_DATA] ModuleNotFoundError: No module named foo")
        self.assertIn("[REDACTED_SECRET]", result.visible_text_excerpt)
        self.assertNotIn("MySecret123", result.visible_text_excerpt)
        self.assertNotIn(fake_secret, result.visible_text_excerpt)
        self.assertEqual(result.uncertainties, ["Bottom status bar text is partially cropped."])

        # Verify normalized (500, 200) -> image (500, 100) -> physical (-1920 + 1000, 100 + 200)
        self.assertEqual(len(result.elements), 1)
        el = result.elements[0]
        self.assertEqual((el.image_x, el.image_y), (500, 100))
        self.assertEqual((el.screen_x, el.screen_y), (-920, 300))


if __name__ == "__main__":
    unittest.main()
