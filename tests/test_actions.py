"""Offline unit tests for bounded AURIX local actions and security boundaries."""

from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import tempfile
import unittest

from aurix.actions import ActionExecutor
from aurix.security import PolicyError, resolve_workspace_path


class TestActionsAndBoundaries(unittest.TestCase):
    """Tests for open_app, get_local_time, create_note, and workspace boundary checks."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name) / "workspace"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_get_local_time_returns_verified_evidence(self) -> None:
        fixed_now = datetime(2026, 12, 8, 14, 30, 5, tzinfo=timezone.utc)
        executor = ActionExecutor(self.workspace, clock=lambda: fixed_now)

        result = executor.get_local_time(action_id="t-1")

        self.assertTrue(result.ok)
        self.assertEqual(result.status, "verified")
        self.assertEqual(result.evidence["date"], "2026-12-08")
        self.assertEqual(result.evidence["time_24h"], "14:30:05")
        self.assertIn("UTC", result.message)

    def test_open_app_allowlist_and_unverified_default(self) -> None:
        launched: list[list[str]] = []

        def fake_launcher(cmd: list[str]) -> int:
            launched.append(cmd)
            return 4321

        executor = ActionExecutor(self.workspace, process_launcher=fake_launcher)

        calc = executor.open_app("calc", action_id="app-1")
        notepad = executor.open_app("Notepad", action_id="app-2")
        explorer = executor.open_app("file explorer", action_id="app-3")

        self.assertEqual(launched, [["calc.exe"], ["notepad.exe"], ["explorer.exe"]])
        self.assertTrue(calc.ok)
        self.assertEqual(calc.status, "unverified")
        self.assertIn("not independently verified", calc.message)
        self.assertEqual(notepad.status, "unverified")
        self.assertEqual(explorer.status, "unverified")

    def test_open_app_verified_when_window_verifier_confirms(self) -> None:
        executor = ActionExecutor(
            self.workspace,
            process_launcher=lambda _cmd: 999,
            window_verifier=lambda _name, pid: pid == 999,
        )
        result = executor.open_app("calculator", action_id="app-ver")
        self.assertEqual(result.status, "verified")
        self.assertTrue(result.evidence["window_verified"])

    def test_open_app_refuses_disallowed_app_and_handles_os_error(self) -> None:
        executor = ActionExecutor(self.workspace, process_launcher=lambda _cmd: 1)
        refused = executor.open_app("powershell", action_id="app-bad")
        self.assertFalse(refused.ok)
        self.assertEqual(refused.status, "failed")
        self.assertEqual(refused.error_code, "APP_NOT_ALLOWED")

        def failing_launcher(_cmd: list[str]) -> int:
            raise FileNotFoundError("not found")

        failing_executor = ActionExecutor(self.workspace, process_launcher=failing_launcher)
        failed = failing_executor.open_app("notepad", action_id="app-err")
        self.assertFalse(failed.ok)
        self.assertEqual(failed.status, "failed")
        self.assertEqual(failed.error_code, "LAUNCH_FAILED")

    def test_create_note_writes_utf8_verifies_and_refuses_overwrite(self) -> None:
        executor = ActionExecutor(self.workspace)
        content = "1. Variables\n2. Loops\n3. Functions (पायथन)"

        first = executor.create_note("Study Plan", content, action_id="note-1")
        self.assertTrue(first.ok)
        self.assertEqual(first.status, "verified")
        self.assertEqual(len(first.artifact_paths), 1)
        saved_path = Path(first.artifact_paths[0])
        self.assertEqual(saved_path.read_text(encoding="utf-8"), content)
        self.assertTrue(first.evidence["verified_match"])

        duplicate = executor.create_note("Study Plan", "OVERWRITE", action_id="note-2")
        self.assertFalse(duplicate.ok)
        self.assertEqual(duplicate.status, "failed")
        self.assertEqual(duplicate.error_code, "DUPLICATE_NOTE")
        self.assertEqual(saved_path.read_text(encoding="utf-8"), content)

    def test_create_note_refuses_traversal_and_reserved_windows_names(self) -> None:
        executor = ActionExecutor(self.workspace)
        bad_titles = [
            "../escape",
            "..\\escape",
            "sub/note",
            "C:\\evil",
            "CON",
            "nul.txt",
            "COM1",
            "bad:name",
            "   ",
            "trailing.",
        ]
        for idx, bad_title in enumerate(bad_titles):
            result = executor.create_note(bad_title, "data", action_id=f"bad-{idx}")
            self.assertFalse(result.ok, f"Expected failure for {bad_title!r}")
            self.assertEqual(result.status, "failed")
            self.assertIn(
                result.error_code,
                {"PATH_TRAVERSAL", "RESERVED_NAME", "INVALID_TITLE"},
            )

    def test_workspace_refuses_junction_and_symlink_escape(self) -> None:
        from unittest import mock

        outside_dir = Path(self.temp_dir.name) / "outside"
        outside_dir.mkdir()
        fake_workspace = Path(self.temp_dir.name) / "ws_link"
        fake_workspace.mkdir()

        # Simulate a Windows reparse point / symlink on the workspace root.
        with mock.patch("aurix.security._is_reparse_or_symlink", return_value=True):
            with self.assertRaises(PolicyError) as ctx:
                resolve_workspace_path(fake_workspace, "note.txt")
            self.assertEqual(ctx.exception.error_code, "JUNCTION_ESCAPE")

        # Simulate canonical realpath escaping outside the approved workspace root.
        real_workspace = Path(os.path.realpath(fake_workspace))
        escaped_target = outside_dir / "note.txt"
        with mock.patch(
            "aurix.security.os.path.realpath",
            side_effect=lambda p: str(escaped_target) if str(p).endswith("note.txt") else str(real_workspace),
        ):
            with self.assertRaises(PolicyError) as ctx2:
                resolve_workspace_path(fake_workspace, "note.txt")
            self.assertEqual(ctx2.exception.error_code, "PATH_TRAVERSAL")


if __name__ == "__main__":
    unittest.main()
