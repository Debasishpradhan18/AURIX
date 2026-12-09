"""M7 Acceptance, Security, Versioning, Optimization & Voice Integration Tests (Tests 1-12)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from aurix.actions import ActionExecutor, ActionResult
from aurix.config import AurixConfig
from aurix.controller import TaskController
from aurix.live import LiveSessionManager
from aurix.memory import MemoryManager, TaskContextManager
from aurix.orchestrator import OrchestrationEngine, OrchestratorState
from aurix.planner import IntentAnalyzer, TaskPlanner
from aurix.tools.builtin import (
    attach_orchestrator_tools,
    attach_workflow_tools,
    create_default_registry,
)
from aurix.workflows import WorkflowStore


def _write_minimal_xlsx(path: Path, headers: list[str], rows: list[list[str | int | float]]) -> None:
    """Create a valid minimal .xlsx OOXML spreadsheet using stdlib zipfile (zero external deps)."""
    def _col_letter(idx: int) -> str:
        return chr(ord("A") + idx)

    all_rows = [headers, *rows]
    row_xml_parts: list[str] = []
    for r_idx, row in enumerate(all_rows, start=1):
        cells: list[str] = []
        for c_idx, val in enumerate(row):
            ref = f"{_col_letter(c_idx)}{r_idx}"
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                cells.append(f'<c r="{ref}"><v>{val}</v></c>')
            else:
                esc = str(val).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
                cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{esc}</t></is></c>')
        row_xml_parts.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(row_xml_parts)}</sheetData>'
        "</worksheet>"
    )
    content_types = (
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
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)


def _build_stack(tmp_path: Path, *, extra_allowed_dirs: tuple[Path, ...] = (), indicators: list[str] | None = None):
    cfg = AurixConfig(
        api_key="test-key",
        workspace_dir=tmp_path,
        allowed_dirs=list(extra_allowed_dirs),
    )
    executor = ActionExecutor(workspace_dir=tmp_path)
    registry = create_default_registry(cfg, action_executor=executor)
    controller = TaskController(executor=executor, registry=registry)
    mem = getattr(registry, "memory_manager")
    orchestrator = OrchestrationEngine(
        registry=registry,
        controller=controller,
        intent_analyzer=IntentAnalyzer(),
        planner=TaskPlanner(registry),
        context=TaskContextManager(),
        memory_manager=mem,
    )
    attach_orchestrator_tools(registry, orchestrator)
    wf_ctrl = attach_workflow_tools(
        registry,
        orchestrator,
        db_path=mem.db_path,
        workspace_dir=tmp_path,
        allowed_dirs=extra_allowed_dirs,
        memory_manager=mem,
        on_indicator=(indicators.append if indicators is not None else None),
    )
    return cfg, registry, controller, orchestrator, wf_ctrl


class TestM7SelfLearningWorkflows(unittest.IsolatedAsyncioTestCase):
    async def test_acceptance_1_2_3_and_11_file_org_restart_reuse_and_delete(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ws = root / "workspace"
            ws.mkdir()
            folder_a = root / "InboxA"
            folder_b = root / "InboxB"
            folder_a.mkdir()
            folder_b.mkdir()
            (folder_a / "notes.txt").write_text("demo", encoding="utf-8")
            (folder_a / "photo.png").write_bytes(b"png")
            (folder_b / "report.pdf").write_bytes(b"%PDF-1.4")
            (folder_b / "budget.csv").write_text("Month,Sales\nJan,100\n", encoding="utf-8")

            indicators: list[str] = []
            _, reg1, ctrl1, _, wf_ctrl1 = _build_stack(
                ws,
                extra_allowed_dirs=(folder_a, folder_b),
                indicators=indicators,
            )
            try:
                # Consent required first
                deny_obs = await ctrl1.execute_tool(
                    "start_workflow_observation",
                    {"workflow_name": "Organize Inbox"},
                    action_id="o0",
                )
                self.assertEqual(deny_obs.status, "approval_required")

                # TEST 1: Demonstrate file organization and save
                obs_ok = await ctrl1.execute_tool(
                    "start_workflow_observation",
                    {"workflow_name": "Organize Inbox", "confirmed": True},
                    action_id="o1",
                )
                self.assertTrue(obs_ok.ok)
                self.assertTrue(any("OBSERVING" in m or "ACTIVE" in m for m in indicators))

                org_res = await ctrl1.execute_tool(
                    "organize_folder",
                    {"folder": str(folder_a), "mode": "by_type", "confirmed": True},
                    action_id="o2",
                )
                self.assertTrue(org_res.ok, org_res.message)
                wf_ctrl1.observer.observe_tool_event(
                    "organize_folder",
                    {"folder": str(folder_a), "mode": "by_type"},
                    result_ok=org_res.ok,
                    result_message=org_res.message,
                )

                save_res = await ctrl1.execute_tool(
                    "control_workflow_observation",
                    {"action": "save", "save_name": "Organize Inbox"},
                    action_id="o3",
                )
                self.assertTrue(save_res.ok, save_res.message)
                wf_id = save_res.evidence["workflow"]["workflow_id"]
                self.assertEqual(save_res.evidence["workflow"]["input_parameters"][0]["name"], "folder")
                self.assertTrue((folder_a / "Documents" / "notes.txt").is_file())
            finally:
                await reg1.close()

            # TEST 2: Simulate full restart and retrieve previously saved workflow
            _, reg2, ctrl2, _, _ = _build_stack(ws, extra_allowed_dirs=(folder_a, folder_b))
            try:
                listed = await ctrl2.execute_tool("manage_workflows", {"action": "list"}, action_id="r1")
                self.assertTrue(listed.ok)
                self.assertEqual(listed.evidence["count"], 1)
                self.assertEqual(listed.evidence["workflows"][0]["workflow_id"], wf_id)

                insp = await ctrl2.execute_tool(
                    "manage_workflows",
                    {"action": "inspect", "workflow": "Organize Inbox"},
                    action_id="r2",
                )
                self.assertTrue(insp.ok)

                # TEST 3: Execute saved workflow on new authorized folder_b
                run_res = await ctrl2.execute_tool(
                    "run_workflow",
                    {
                        "workflow": "Organize Inbox",
                        "inputs_json": json.dumps({"folder": str(folder_b)}),
                        "approved": True,
                    },
                    action_id="r3",
                )
                self.assertTrue(run_res.ok, run_res.message)
                self.assertTrue((folder_b / "Documents" / "report.pdf").is_file())
                self.assertTrue((folder_b / "Spreadsheets" / "budget.csv").is_file())

                # TEST 11: Delete workflow and verify removed from active retrieval
                del_res = await ctrl2.execute_tool(
                    "manage_workflows",
                    {"action": "delete", "workflow": "Organize Inbox"},
                    action_id="r4",
                )
                self.assertTrue(del_res.ok)
                listed_after = await ctrl2.execute_tool("manage_workflows", {"action": "list"}, action_id="r5")
                self.assertEqual(listed_after.evidence["count"], 0)
                run_deleted = await ctrl2.execute_tool(
                    "run_workflow",
                    {"workflow": "Organize Inbox"},
                    action_id="r6",
                )
                self.assertFalse(run_deleted.ok)
            finally:
                await reg2.close()

    async def test_acceptance_4_6_and_7_spreadsheet_adaptive_improvement_and_rollback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            sales_xlsx = ws / "sales_jan.xlsx"
            _write_minimal_xlsx(
                sales_xlsx,
                ["Region", "Revenue"],
                [["North", 1200], ["South", 1850], ["West", 950]],
            )

            _, reg, ctrl, _, wf_ctrl = _build_stack(ws)
            try:
                # TEST 4: Demonstrate spreadsheet analysis workflow (.xlsx + chart + summary doc)
                await ctrl.execute_tool(
                    "start_workflow_observation",
                    {"workflow_name": "Daily Sales Report", "confirmed": True},
                    action_id="s0",
                )
                res1 = await ctrl.execute_tool(
                    "analyze_spreadsheet",
                    {
                        "path_or_query": "sales_jan.xlsx",
                        "folder": "workspace",
                        "metric_column": "Revenue",
                        "group_by": "Region",
                        "generate_chart": True,
                        "chart_type": "bar",
                    },
                    action_id="s1",
                )
                self.assertTrue(res1.ok, res1.message)
                self.assertEqual(res1.evidence["numeric_stats"]["Revenue"]["sum"], 4000.0)
                self.assertTrue(Path(res1.evidence["chart_path"]).is_file())

                wf_ctrl.observer.observe_tool_event(
                    "analyze_spreadsheet",
                    {
                        "path_or_query": "sales_jan.xlsx",
                        "folder": "workspace",
                        "metric_column": "Revenue",
                        "group_by": "Region",
                        "generate_chart": True,
                        "chart_type": "bar",
                    },
                    result_ok=res1.ok,
                    result_message=res1.message,
                )

                save_res = await ctrl.execute_tool(
                    "control_workflow_observation",
                    {"action": "save", "save_name": "Daily Sales Report"},
                    action_id="s2",
                )
                self.assertTrue(save_res.ok)

                # TEST 6: Adaptive improvement with diff + approval gate
                prop = await ctrl.execute_tool(
                    "improve_workflow",
                    {
                        "action": "propose_fix",
                        "workflow": "Daily Sales Report",
                        "feedback": "Your report format is incorrect. Use a line chart.",
                    },
                    action_id="s3",
                )
                self.assertEqual(prop.status, "approval_required")
                self.assertEqual(prop.evidence["draft_version"]["version"], 2)
                self.assertEqual(
                    prop.evidence["draft_version"]["steps"][0]["tool_args"]["chart_type"],
                    "line",
                )

                # Active workflow is still v1 until approved
                cur_v1 = await ctrl.execute_tool(
                    "manage_workflows",
                    {"action": "inspect", "workflow": "Daily Sales Report"},
                    action_id="s4",
                )
                self.assertEqual(cur_v1.evidence["workflow"]["version"], 1)

                # Compare v1 vs v2
                cmp_res = await ctrl.execute_tool(
                    "improve_workflow",
                    {"action": "compare", "workflow": "Daily Sales Report", "target_version": 2},
                    action_id="s5",
                )
                self.assertTrue(cmp_res.ok)
                self.assertEqual(cmp_res.evidence["from_version"], 1)
                self.assertEqual(cmp_res.evidence["to_version"], 2)

                # Approve v2
                app_res = await ctrl.execute_tool(
                    "improve_workflow",
                    {"action": "approve", "workflow": "Daily Sales Report", "target_version": 2, "confirmed": True},
                    action_id="s6",
                )
                self.assertTrue(app_res.ok)
                self.assertEqual(app_res.evidence["workflow"]["version"], 2)

                # Execute v2 and verify line chart artifact generated
                run_v2 = await ctrl.execute_tool(
                    "run_workflow",
                    {"workflow": "Daily Sales Report", "approved": True},
                    action_id="s7",
                )
                self.assertTrue(run_v2.ok, run_v2.message)
                self.assertTrue(any("line" in p for p in run_v2.artifact_paths))

                # TEST 7: Rollback to v1
                rb_res = await ctrl.execute_tool(
                    "improve_workflow",
                    {"action": "rollback", "workflow": "Daily Sales Report", "target_version": 1},
                    action_id="s8",
                )
                self.assertTrue(rb_res.ok)
                self.assertEqual(rb_res.evidence["workflow"]["version"], 1)
                self.assertEqual(
                    rb_res.evidence["workflow"]["steps"][0]["tool_args"]["chart_type"],
                    "bar",
                )
            finally:
                await reg.close()

    async def test_acceptance_5_repetition_learning_and_optimization(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            (ws / "q1.csv").write_text("Item,Cost\nA,10\nB,20\n", encoding="utf-8")
            _, reg, ctrl, orchestrator, wf_ctrl = _build_stack(ws)
            try:
                # TEST 5: Repeat the same multi-step pattern twice -> suggestion emitted, NOT auto-activated
                step_spec = [
                    {
                        "tool_name": "analyze_spreadsheet",
                        "description": "Analyze CSV",
                        "tool_args": {"path_or_query": "q1.csv", "folder": "workspace"},
                    }
                ]
                first_sug = wf_ctrl.learner.observe_completed_execution(
                    title="Weekly Cost Check",
                    steps=step_spec,
                )
                self.assertIsNone(first_sug)

                second_sug = wf_ctrl.learner.observe_completed_execution(
                    title="Weekly Cost Check",
                    steps=step_spec,
                )
                self.assertIsNotNone(second_sug)
                assert second_sug is not None
                self.assertIn("Would you like me to create a reusable workflow?", second_sug.suggested_prompt)
                # Verify NOT auto-activated yet
                listed_before = await ctrl.execute_tool("manage_workflows", {"action": "list"}, action_id="l1")
                self.assertEqual(listed_before.evidence["count"], 0)

                # Require explicit approval before activating suggestion
                deny_create = await ctrl.execute_tool(
                    "manage_workflows",
                    {"action": "create_from_suggestion", "workflow": "Weekly Cost Check", "confirmed": False},
                    action_id="l2",
                )
                self.assertEqual(deny_create.status, "approval_required")

                ok_create = await ctrl.execute_tool(
                    "manage_workflows",
                    {"action": "create_from_suggestion", "workflow": "Weekly Cost Check", "confirmed": True},
                    action_id="l3",
                )
                self.assertTrue(ok_create.ok)

                # Stage 9 Optimization test: observe redundant repeated step, then optimize with approval
                await ctrl.execute_tool(
                    "start_workflow_observation",
                    {"workflow_name": "Redundant Check", "confirmed": True},
                    action_id="opt0",
                )
                wf_ctrl.observer.record_action(
                    application="FileSystem",
                    action_type="open_folder",
                    target_element="workspace",
                    parameters={"folder": "workspace"},
                    tool_name="open_folder",
                )
                wf_ctrl.observer.record_action(
                    application="Document",
                    action_type="load_document",
                    target_element="q1.csv",
                    parameters={"path_or_query": "q1.csv", "folder": "workspace"},
                    tool_name="read_document",
                )
                wf_ctrl.observer.record_action(
                    application="Spreadsheet",
                    action_type="analyze_spreadsheet",
                    target_element="q1.csv",
                    parameters={"path_or_query": "q1.csv", "folder": "workspace"},
                    tool_name="analyze_spreadsheet",
                )
                await ctrl.execute_tool("control_workflow_observation", {"action": "save"}, action_id="opt1")
                opt_prop = await ctrl.execute_tool(
                    "improve_workflow",
                    {"action": "optimize", "workflow": "Redundant Check"},
                    action_id="opt2",
                )
                self.assertEqual(opt_prop.status, "approval_required")
                self.assertLess(
                    len(opt_prop.evidence["draft_version"]["steps"]),
                    3,
                )
            finally:
                await reg.close()

    async def test_acceptance_8_9_10_and_12_stop_secrets_preconditions_and_cancel(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            indicators: list[str] = []
            cfg, reg, ctrl, orchestrator, wf_ctrl = _build_stack(ws, indicators=indicators)
            try:
                # TEST 8: Stop observation immediately via voice tool and emergency_stop
                await ctrl.execute_tool(
                    "start_workflow_observation",
                    {"workflow_name": "Stop Demo", "confirmed": True},
                    action_id="st1",
                )
                self.assertTrue(wf_ctrl.observer.is_observing)
                live_mgr = LiveSessionManager(cfg, ctrl, registry=reg, orchestrator=orchestrator, text_only=True)
                live_mgr.emergency_stop()
                self.assertFalse(wf_ctrl.observer.is_observing)
                self.assertTrue(any("STOPPED" in ind for ind in indicators))
                ctrl.clear_stop()

                # TEST 9: Credentials/secrets excluded from workflow capture & rejected as inputs
                sec1_res = await ctrl.execute_tool(
                    "start_workflow_observation",
                    {"workflow_name": "Login Test", "confirmed": True},
                    action_id="sec1",
                )
                self.assertTrue(sec1_res.ok, sec1_res.message)
                sec_act = wf_ctrl.observer.record_action(
                    application="Browser",
                    action_type="enter_text",
                    target_element="password input box",
                    parameters={"target": "password", "value": "MySuperSecretPassword123!"},
                    tool_name="browser_interact",
                )
                self.assertFalse(sec_act["recorded"])
                self.assertEqual(sec_act["error_code"], "SENSITIVE_ACTION_EXCLUDED")

                key_act = wf_ctrl.observer.record_action(
                    application="Notepad",
                    action_type="enter_text",
                    target_element="notes",
                    parameters={"value": "AIzaSySecretTokenValue1234567890"},
                    tool_name="interact_ui",
                )
                self.assertFalse(key_act["recorded"])

                save_empty = await ctrl.execute_tool("control_workflow_observation", {"action": "save"}, action_id="sec2")
                self.assertFalse(save_empty.ok)

                # TEST 10: Invalid precondition workflow stops safely and records explanation
                (ws / "temp_data.csv").write_text("Col\n1\n", encoding="utf-8")
                await ctrl.execute_tool(
                    "start_workflow_observation",
                    {"workflow_name": "Missing File Test", "confirmed": True},
                    action_id="pre1",
                )
                wf_ctrl.observer.observe_tool_event(
                    "analyze_spreadsheet",
                    {"path_or_query": "temp_data.csv", "folder": "workspace"},
                    result_ok=True,
                )
                await ctrl.execute_tool("control_workflow_observation", {"action": "save"}, action_id="pre2")

                # Remove prerequisite file so precondition breaks cleanly
                (ws / "temp_data.csv").unlink()
                pre_fail = await ctrl.execute_tool(
                    "run_workflow",
                    {"workflow": "Missing File Test"},
                    action_id="pre3",
                )
                self.assertFalse(pre_fail.ok)
                self.assertIn("Precondition failed", pre_fail.message)

                why = await ctrl.execute_tool(
                    "manage_workflows",
                    {"action": "why_failed", "workflow": "Missing File Test"},
                    action_id="pre4",
                )
                self.assertTrue(why.ok)
                self.assertIn("Precondition failed", why.message)

                # TEST 12: Safe cancellation mid-execution
                started = asyncio.Event()

                async def _slow_tool(query: str, *, action_id: str) -> ActionResult:
                    started.set()
                    await asyncio.sleep(5.0)
                    return ActionResult(action_id=action_id, tool_name="browser_search_google", status="verified", ok=True, message="done")

                # Swap browser_search_google handler temporarily on registry for slow cancellation check
                orig_spec = reg.get("browser_search_google")
                assert orig_spec is not None
                orig_handler = orig_spec.handler
                orig_spec.handler = _slow_tool
                try:
                    await ctrl.execute_tool(
                        "start_workflow_observation",
                        {"workflow_name": "Cancellable Search", "confirmed": True},
                        action_id="c1",
                    )
                    wf_ctrl.observer.observe_tool_event(
                        "browser_search_google",
                        {"query": "slow test"},
                        result_ok=True,
                    )
                    await ctrl.execute_tool("control_workflow_observation", {"action": "save"}, action_id="c2")

                    run_task = asyncio.create_task(
                        ctrl.execute_tool("run_workflow", {"workflow": "Cancellable Search"}, action_id="c3")
                    )
                    await asyncio.wait_for(started.wait(), timeout=2.0)
                    orchestrator.cancel_task()
                    cancelled_res = await asyncio.wait_for(run_task, timeout=2.0)
                    self.assertEqual(cancelled_res.status, "cancelled")
                finally:
                    orig_spec.handler = orig_handler
            finally:
                await reg.close()


if __name__ == "__main__":
    unittest.main()
