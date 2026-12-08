"""Tests for M4.1 Screen Capture Engine (permissions, multi-monitor, scaling, optimization, in-memory)."""

from __future__ import annotations

from pathlib import Path
import tempfile
import unittest

from PIL import Image

from aurix.vision.screen_capture import (
    CaptureRect,
    ScreenCaptureEngine,
    ScreenPermissionError,
)


class _FakeMSSImage:
    def __init__(self, width: int, height: int, color: tuple[int, int, int] = (30, 80, 140)) -> None:
        self.size = (width, height)
        # BGRX 4 bytes per pixel
        b, g, r = color[2], color[1], color[0]
        self.bgra = bytes([b, g, r, 255]) * (width * height)


class _FakeMSS:
    def __init__(self) -> None:
        self.monitors = [
            {"left": -1920, "top": 0, "width": 5760, "height": 2160},
            {"left": 0, "top": 0, "width": 3840, "height": 2160},
            {"left": -1920, "top": 0, "width": 1920, "height": 1080},
        ]
        self.grabbed_rects: list[dict[str, int]] = []

    def __enter__(self) -> _FakeMSS:
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def grab(self, rect: dict[str, int]) -> _FakeMSSImage:
        self.grabbed_rects.append(rect)
        return _FakeMSSImage(rect["width"], rect["height"])


class TestM41ScreenCapture(unittest.TestCase):
    """M4.1 verification tests."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name) / "workspace"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_permission_required_by_default_and_session_grant(self) -> None:
        fake_mss = _FakeMSS()
        engine = ScreenCaptureEngine(self.workspace, mss_factory=lambda: fake_mss)

        with self.assertRaises(ScreenPermissionError):
            engine.capture(mode="active_window", confirmed=False)
        self.assertEqual(len(fake_mss.grabbed_rects), 0)

        engine.set_session_permission(True)
        shot = engine.capture(mode="monitor", monitor_index=2)
        self.assertEqual(shot.original_width, 1920)
        self.assertIsNone(shot.saved_path)

    def test_multi_monitor_and_active_window_downscale_and_coord_mapping(self) -> None:
        fake_mss = _FakeMSS()
        notices: list[str] = []

        # Simulate a 3200x1800 active window positioned on secondary monitor (-1920, 0).
        engine = ScreenCaptureEngine(
            self.workspace,
            mss_factory=lambda: fake_mss,
            active_window_fn=lambda: (CaptureRect(-1800, 100, 3200, 1800), "Notepad", "notepad.exe"),
            on_capture_notice=notices.append,
            max_dimension=1600,
        )

        monitors = engine.list_monitors()
        self.assertEqual(len(monitors), 2)
        self.assertEqual(monitors[1].left, -1920)

        shot = engine.capture(mode="active_window", confirmed=True)
        self.assertEqual(shot.width, 1600)
        self.assertEqual(shot.height, 900)
        self.assertAlmostEqual(shot.scale_x, 2.0)
        self.assertAlmostEqual(shot.scale_y, 2.0)
        self.assertEqual(shot.window_title, "Notepad")
        self.assertEqual(shot.process_name, "notepad.exe")
        self.assertIsNone(shot.saved_path)
        self.assertFalse((self.workspace / "screenshots").exists())
        self.assertTrue(any("Screen access active" in n for n in notices))

        # Coordinate mapping from resized AI image back to physical desktop coordinates:
        px, py = shot.to_screen_coords(800, 450)
        self.assertEqual((px, py), (-1800 + 1600, 100 + 900))

    def test_region_clamp_and_explicit_save_to_disk(self) -> None:
        fake_mss = _FakeMSS()
        engine = ScreenCaptureEngine(self.workspace, mss_factory=lambda: fake_mss)

        shot = engine.capture(
            mode="region",
            region=CaptureRect(-5000, -500, 800, 600),
            confirmed=True,
            save_to_disk=True,
            label="clip",
            prefer_jpeg=False,
        )
        self.assertEqual(shot.mime_type, "image/png")
        self.assertIsNotNone(shot.saved_path)
        assert shot.saved_path is not None
        self.assertTrue(shot.saved_path.exists())
        with Image.open(shot.saved_path) as img:
            self.assertEqual(img.format, "PNG")

    def test_real_windows_monitor_enumeration_and_in_memory_capture(self) -> None:
        engine = ScreenCaptureEngine(self.workspace)
        monitors = engine.list_monitors()
        self.assertGreaterEqual(len(monitors), 1)
        self.assertGreater(monitors[0].width, 0)
        self.assertGreater(monitors[0].height, 0)

        # In-memory capture of tiny 100x100 region (no file saved) with explicit confirmed=True.
        shot = engine.capture(
            mode="region",
            region=CaptureRect(monitors[0].left, monitors[0].top, 100, 100),
            confirmed=True,
            save_to_disk=False,
        )
        self.assertEqual(shot.width, 100)
        self.assertEqual(shot.height, 100)
        self.assertGreater(len(shot.image_bytes), 100)
        self.assertIsNone(shot.saved_path)


if __name__ == "__main__":
    unittest.main()
