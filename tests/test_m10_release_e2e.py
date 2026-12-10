"""M10 Final Production Release End-to-End Test Suite (20 E2E Scenarios + Security/Offline/Crash Checks)."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from aurix import __version__
from aurix.actions import ActionResult
from aurix.config import AurixConfig
from aurix.diagnostics import write_crash_report
from aurix.orchestrator.state import OrchestratorState
from aurix.tools.registry import ToolParam, ToolSpec
from aurix.ui.backend_bridge import AurixBackendHost
from aurix.ui.first_launch import FirstLaunchWizard
from aurix.ui.main_window import AurixMainWindow
from aurix.ui.settings_store import UiSettings, load_ui_settings, mask_secret


def _write_minimal_xlsx(path: Path, headers: list[str], rows: list[list[str | int | float]]) -> None:
    def _col(idx: int) -> str:
        return chr(ord("A") + idx)

    row_xml: list[str] = []
    for r_idx, row in enumerate([headers, *rows], start=1):
        cells: list[str] = []
        for c_idx, val in enumerate(row):
            ref = f"{_col(c_idx)}{r_idx}"
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                cells.append(f'<c r="{ref}"><v>{val}</v></c>')
            else:
                esc = str(val).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{esc}</t></is></c>')
        row_xml.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml)}</sheetData></worksheet>'
    )
    ct = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/contenttypes">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    wb = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets></workbook>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", ct)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", wb)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)


class TestM10ReleaseEndToEnd(unittest.TestCase):
    """Verifies M10 desktop 10-page UI, 20 E2E scenarios, offline mode, security & crash diagnostics."""

    app: QApplication

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_release_version_and_crash_report_secret_redaction(self) -> None:
        self.assertEqual(__version__, "1.0.0")
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            secret = "AIzaSyFakeTestSecretKeyDoNotLeak9999"
            try:
                raise RuntimeError(f"Failure carrying token {secret}")
            except RuntimeError as exc:
                _, _, tb = sys.exc_info()
                report_path = write_crash_report(ws, RuntimeError, exc, tb, secrets_to_redact=(secret,))
            self.assertIsNotNone(report_path)
            assert report_path is not None and report_path.is_file()
            text = report_path.read_text(encoding="utf-8")
            self.assertNotIn(secret, text)
            self.assertNotIn("AIzaSy", text)

    def test_first_launch_wizard_saves_env_without_json_secret_leak(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            env_path = ws / "isolated.env"
            cfg = AurixConfig(api_key="", workspace_dir=ws)
            backend = AurixBackendHost(config=cfg, headless_no_live=True)
            try:
                wiz = FirstLaunchWizard(backend, env_path=env_path)
                wiz.ed_api_key.setText("AIzaSyTempWizardKey4321")
                wiz.cmb_browser.setCurrentText("edge")
                wiz._on_save()
                self.assertTrue(env_path.is_file())
                self.assertIn("GEMINI_API_KEY=AIzaSyTempWizardKey4321", env_path.read_text(encoding="utf-8"))
                settings_text = backend.settings_path.read_text(encoding="utf-8")
                self.assertNotIn("AIzaSyTempWizardKey4321", settings_text)
                self.assertTrue(load_ui_settings(backend.settings_path).first_launch_completed)
            finally:
                os.environ.pop("GEMINI_API_KEY", None)
                backend.shutdown()

    def test_20_e2e_acceptance_scenarios_mocked_and_real_local(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            cfg = AurixConfig(api_key="AIzaSyE2ETestKey8888", workspace_dir=ws, allowed_dirs=[ws])
            backend = AurixBackendHost(config=cfg, headless_no_live=True)

            # Register deterministic mocks ONLY for external desktop/browser/UI actions
            state_flags = {"open_app_fail_once": True}

            async def _mock_open_app(app_name: str, *, action_id: str) -> ActionResult:
                if app_name.lower() == "flakyapp" and state_flags["open_app_fail_once"]:
                    state_flags["open_app_fail_once"] = False
                    return ActionResult(
                        action_id=action_id,
                        tool_name="open_app",
                        status="failed",
                        ok=False,
                        message="Transient launch timeout",
                        error_code="APP_TIMEOUT",
                    )
                return ActionResult(
                    action_id=action_id,
                    tool_name="open_app",
                    status="verified",
                    ok=True,
                    message=f"Verified launch of {app_name}",
                )

            async def _mock_yt(query: str, result_index: int = 1, browser: str = "auto", *, action_id: str) -> ActionResult:
                return ActionResult(
                    action_id=action_id,
                    tool_name="youtube_play",
                    status="verified",
                    ok=True,
                    message=f"Playing '{query}' on YouTube (mock browser verification).",
                    evidence={"query": query, "result_index": result_index},
                )

            async def _mock_interact(
                action: str,
                target: str = "",
                value: str = "",
                expected_window: str = "",
                confirmed: bool = False,
                **kwargs,
            ) -> ActionResult:
                act_id = str(kwargs.get("action_id", "ui-1"))
                if ("send" in target.lower() or "submit" in target.lower()) and not confirmed:
                    return ActionResult(
                        action_id=act_id,
                        tool_name="interact_ui",
                        status="approval_required",
                        ok=False,
                        message="Sending message requires explicit user approval.",
                        error_code="CONFIRMATION_REQUIRED",
                    )
                return ActionResult(
                    action_id=act_id,
                    tool_name="interact_ui",
                    status="verified",
                    ok=True,
                    message=f"Executed {action} on '{target}' in '{expected_window}'",
                )

            async def _mock_inspect_screen(
                mode: str = "active_window",
                question: str = "",
                confirmed: bool = False,
                *,
                action_id: str,
            ) -> ActionResult:
                if not confirmed:
                    return ActionResult(
                        action_id=action_id,
                        tool_name="inspect_screen",
                        status="approval_required",
                        ok=False,
                        message="Permission needed before capturing screen.",
                        error_code="CONFIRMATION_REQUIRED",
                    )
                return ActionResult(
                    action_id=action_id,
                    tool_name="inspect_screen",
                    status="verified",
                    ok=True,
                    message="Observed active IDE window and test panel (in-memory only).",
                    evidence={"mode": mode, "question": question, "saved_to_disk": False},
                )

            backend.registry.register(
                ToolSpec(
                    name="open_app",
                    description="mock app open",
                    params=(ToolParam("app_name", "string", "app", required=True),),
                    handler=_mock_open_app,
                )
            )
            backend.registry.register(
                ToolSpec(
                    name="youtube_play",
                    description="mock youtube",
                    params=(
                        ToolParam("query", "string", "q", required=True),
                        ToolParam("result_index", "integer", "idx", required=False),
                        ToolParam("browser", "string", "b", required=False),
                    ),
                    handler=_mock_yt,
                )
            )
            backend.registry.register(
                ToolSpec(
                    name="interact_ui",
                    description="mock ui interact",
                    params=(
                        ToolParam("action", "string", "act", required=True),
                        ToolParam("target", "string", "t", required=False),
                        ToolParam("value", "string", "v", required=False),
                        ToolParam("expected_window", "string", "w", required=False),
                        ToolParam("confirmed", "boolean", "c", required=False),
                    ),
                    handler=_mock_interact,
                )
            )
            backend.registry.register(
                ToolSpec(
                    name="inspect_screen",
                    description="mock inspect screen",
                    params=(
                        ToolParam("mode", "string", "m", required=False),
                        ToolParam("question", "string", "q", required=False),
                        ToolParam("confirmed", "boolean", "c", required=False),
                    ),
                    handler=_mock_inspect_screen,
                )
            )

            # Prepare real local workspace files for Tests 7, 8, 10
            (ws / "internship_report.txt").write_text(
                "Internship Summary: Built autonomous voice desktop agents with M0-M10 reliability.",
                encoding="utf-8",
            )
            _write_minimal_xlsx(
                ws / "quarterly_sales.xlsx",
                ["Region", "Revenue"],
                [["North", 1000], ["South", 2000]],
            )

            backend.start(auto_connect_live=False)
            window = AurixMainWindow(backend)
            try:
                # 1. Start AURIX desktop interface & verify all 10 required pages render
                window.show()
                self.assertEqual(window.stack.count(), 10)
                for idx in range(10):
                    window.switch_page(idx)
                    self.app.processEvents()
                self.assertIn("1.0", window.windowTitle())

                # 2. Wake word activation + false-trigger silence check
                silence = b"\x00\x00" * 320
                self.assertFalse(backend.wake_word.feed_pcm_16k(silence).detected)
                wake_res = backend.wake_word.trigger_push_to_talk(source="wake_word_test")
                self.assertTrue(wake_res.detected)
                backend.activate_aurix(source="wake_word_test")

                # 3. Natural conversation message flow
                backend._on_live_event(type("E", (), {"kind": "user_transcript", "message": "Hello AURIX"})())
                backend._on_live_event(type("E", (), {"kind": "assistant_text", "message": "Hello! Ready to help."})())
                self.assertGreaterEqual(len(backend.messages), 2)

                # 4. Open YouTube and play requested song (mocked browser)
                out_yt = backend.submit_coro(
                    backend.orchestrator.handle_instruction("Open YouTube and play Believer by Imagine Dragons")
                ).result(timeout=5.0)
                self.assertEqual(out_yt.state, OrchestratorState.COMPLETED, out_yt.message)

                # 5 & 6. Open WhatsApp, find contact, draft without sending, and require approval before sending
                out_wa = backend.submit_coro(
                    backend.orchestrator.handle_instruction("Open WhatsApp and prepare a message to Alex saying hello without sending")
                ).result(timeout=5.0)
                self.assertEqual(out_wa.state, OrchestratorState.COMPLETED, out_wa.message)
                send_res = backend.submit_coro(
                    backend.controller.execute_tool(
                        "interact_ui",
                        {"action": "click", "target": "Send", "expected_window": "WhatsApp", "confirmed": False},
                        action_id="e2e-6-send",
                    )
                ).result(timeout=5.0)
                self.assertEqual(send_res.status, "approval_required")

                # Verify Permission Center approval rejection blocks screen vision cleanly
                out_perm = backend.submit_coro(
                    backend.orchestrator.handle_instruction("Describe what is currently on my screen")
                ).result(timeout=5.0)
                self.assertEqual(out_perm.state, OrchestratorState.AWAITING_APPROVAL, out_perm.message)
                backend._handle_orchestration_outcome(out_perm)
                self.assertEqual(len(backend.pending_approvals), 1)
                req_id = backend.pending_approvals[0].request_id
                backend.resolve_approval(req_id, "reject")
                time.sleep(0.15)
                self.assertEqual(backend.orchestrator.state, OrchestratorState.CANCELLED)

                # 7. Real local file search in authorized workspace
                res_search = backend.submit_coro(
                    backend.controller.execute_tool("search_files", {"query": "internship", "folder": "workspace"}, action_id="e2e-7")
                ).result(timeout=5.0)
                self.assertTrue(res_search.ok, res_search.message)
                self.assertGreaterEqual(len(res_search.evidence.get("matches", [])), 1)

                # 8. Real document read & summary creation
                res_read = backend.submit_coro(
                    backend.controller.execute_tool("read_document", {"path_or_query": "internship_report.txt", "folder": "workspace"}, action_id="e2e-8a")
                ).result(timeout=5.0)
                self.assertTrue(res_read.ok, res_read.message)
                self.assertIn("autonomous voice desktop agents", str(res_read.evidence))

                # 9. Real PowerPoint presentation generation (.pptx via python-pptx)
                slides_json = json.dumps([
                    {"title": "AURIX AI 1.0", "bullets": ["Voice-first execution", "Verified tools"]},
                    {"title": "Safety & Memory", "bullets": ["Approval gates", "Local SQLite FTS5"]},
                ])
                res_pptx = backend.submit_coro(
                    backend.controller.execute_tool(
                        "create_presentation",
                        {"title": "AURIX Overview", "slides_json": slides_json, "folder": "workspace", "open_after": False},
                        action_id="e2e-9",
                    )
                ).result(timeout=10.0)
                self.assertTrue(res_pptx.ok, res_pptx.message)
                self.assertTrue(Path(res_pptx.artifact_paths[0]).is_file())

                # 10. Real Excel spreadsheet analysis (.xlsx)
                res_xlsx = backend.submit_coro(
                    backend.controller.execute_tool(
                        "analyze_spreadsheet",
                        {"path_or_query": "quarterly_sales.xlsx", "folder": "workspace", "metric_column": "Revenue", "group_by": "Region"},
                        action_id="e2e-10",
                    )
                ).result(timeout=10.0)
                self.assertTrue(res_xlsx.ok, res_xlsx.message)
                self.assertEqual(res_xlsx.evidence["numeric_stats"]["Revenue"]["sum"], 3000.0)

                # 11. Screen vision permission check & mocked understanding
                out_vis = backend.submit_coro(
                    backend.orchestrator.handle_instruction("Describe what is currently on my screen")
                ).result(timeout=5.0)
                self.assertEqual(out_vis.state, OrchestratorState.AWAITING_APPROVAL)
                out_vis_ok = backend.submit_coro(backend.orchestrator.approve_pending(approved=True)).result(timeout=5.0)
                self.assertEqual(out_vis_ok.state, OrchestratorState.COMPLETED)

                # 12. Multi-step task & History/Tasks refresh
                out_multi = backend.submit_coro(
                    backend.orchestrator.handle_instruction("Search internship report in workspace and create summary note")
                ).result(timeout=5.0)
                self.assertIn(out_multi.state, (OrchestratorState.COMPLETED, OrchestratorState.AWAITING_APPROVAL))
                window.refresh_all()

                # 13 & 18. M6 persistent memory + persistent settings across backend restart
                assert backend.memory_manager is not None
                backend.memory_manager.remember("My preferred release browser is edge", category="preference")
                new_settings = UiSettings(offline_mode=True, voice_name="Aoede", reduced_motion=True, first_launch_completed=True)
                self.assertEqual(backend.update_and_save_settings(new_settings), [])
                backend.shutdown()

                backend2 = AurixBackendHost(config=cfg, headless_no_live=True)
                backend2.start(auto_connect_live=False)
                try:
                    self.assertTrue(backend2.settings.offline_mode)
                    self.assertEqual(backend2.settings.voice_name, "Aoede")
                    recalled = backend2.memory_manager.recall("preferred release browser")
                    self.assertTrue(any("edge" in h.record.content.lower() for h in recalled))

                    # 14. Execute approved M7 workflow
                    backend2.workflow_observer.start_observation("Open Calc Flow", confirmed=True)
                    backend2.workflow_observer.observe_tool_event("get_local_time", {}, result_ok=True)
                    backend2.workflow_observer.stop_observation()
                    wf, _ = backend2.workflow_controller.extractor.extract_workflow(backend2.workflow_observer.last_completed_session)
                    assert wf is not None
                    backend2.workflow_store.save_workflow(wf)
                    wf_out = backend2.submit_coro(backend2.workflow_executor.execute_workflow(wf.name, approved=True)).result(timeout=5.0)
                    self.assertEqual(wf_out.state, OrchestratorState.COMPLETED)

                    # 15. Recover from simulated execution failure (retry opens FlakyApp on 2nd attempt)
                    backend2.registry.register(
                        ToolSpec(
                            name="open_app",
                            description="mock flaky app",
                            params=(ToolParam("app_name", "string", "app", required=True),),
                            handler=_mock_open_app,
                        )
                    )
                    rec_res = backend2.submit_coro(
                        backend2.controller.execute_tool("open_app", {"app_name": "FlakyApp"}, action_id="e2e-15a")
                    ).result(timeout=5.0)
                    self.assertFalse(rec_res.ok)
                    rec_ok = backend2.submit_coro(
                        backend2.controller.execute_tool("open_app", {"app_name": "FlakyApp"}, action_id="e2e-15b")
                    ).result(timeout=5.0)
                    self.assertTrue(rec_ok.ok)

                    # 16. Cancel ongoing operation locally
                    backend2.workflow_observer.start_observation("Stop Me Flow", confirmed=True)
                    backend2.emergency_stop()
                    self.assertFalse(backend2.workflow_observer.is_observing)
                    backend2.controller.clear_stop()

                    # 17. Offline Mode blocks cloud-only reasoning without pretending offline LLM works, while allowing local health
                    fut_off = backend2.send_user_message("Search Google for quantum computing news")
                    if fut_off is not None:
                        fut_off.result(timeout=5.0)
                    self.assertIn("Offline Mode", backend2.latest_reply)
                    h_res = backend2.submit_coro(
                        backend2.controller.execute_tool("get_system_health", {}, action_id="e2e-17")
                    ).result(timeout=5.0)
                    self.assertTrue(h_res.ok, h_res.message)

                    # 19. Mask secret verification
                    self.assertNotIn("AIzaSyE2E", mask_secret(cfg.api_key))
                finally:
                    # 20. Clean shutdown verification
                    backend2.shutdown()
                    self.assertIsNone(backend2._thread)
            finally:
                window.exit_application()
                self.app.processEvents()


if __name__ == "__main__":
    unittest.main()
