"""M8.5 Integrated Memory (M6) and Self-Learning Workflow (M7) Management Interface."""

from __future__ import annotations

import json

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


class MemoryWorkflowPage(QWidget):
    """Unified GUI manager for M6 memories/preferences/summaries and M7 workflows/versioning."""

    memory_toggled = Signal(bool)
    private_session_toggled = Signal(bool)
    retention_changed = Signal(int)
    run_workflow_requested = Signal(str, str)

    def __init__(self, backend, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.backend = backend

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        title = QLabel("Memory & Self-Learning Workflows")
        title.setObjectName("PageTitle")
        root.addWidget(title)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_memory_tab(), "Long-Term Memory (M6)")
        self.tabs.addTab(self._build_workflow_tab(), "Learned Workflows (M7)")
        root.addWidget(self.tabs, stretch=1)

    # ------------------------------------------------------------------
    # M6 Memory Management Tab
    # ------------------------------------------------------------------

    def _build_memory_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        top_bar = QHBoxLayout()
        self.mem_search = QLineEdit()
        self.mem_search.setPlaceholderText("Search memories, projects, or episodes...")
        self.btn_mem_search = QPushButton("Search")
        self.btn_mem_edit = QPushButton("Edit Selected")
        self.btn_mem_del = QPushButton("Delete Selected")
        self.btn_mem_del.setObjectName("DangerBtn")
        self.btn_mem_prefs = QPushButton("View Preferences")

        self.btn_mem_search.clicked.connect(self.refresh_memory_view)
        self.mem_search.returnPressed.connect(self.refresh_memory_view)
        self.btn_mem_edit.clicked.connect(self._edit_selected_memory)
        self.btn_mem_del.clicked.connect(self._delete_selected_memory)
        self.btn_mem_prefs.clicked.connect(self._show_preferences)

        for w in (
            self.mem_search,
            self.btn_mem_search,
            self.btn_mem_edit,
            self.btn_mem_del,
            self.btn_mem_prefs,
        ):
            top_bar.addWidget(w)
        lay.addLayout(top_bar)

        priv_row = QHBoxLayout()
        self.chk_mem_enabled = QCheckBox("Enable Persistent Memory")
        self.chk_mem_enabled.setChecked(self.backend.settings.memory_enabled)
        self.chk_private = QCheckBox("Private Session (No Persistence)")
        self.chk_private.setChecked(self.backend.settings.private_session)
        self.cmb_retention = QComboBox()
        self.cmb_retention.addItems(["30 days", "90 days", "365 days (Long-Term)", "Permanent"])
        self.cmb_retention.setCurrentIndex(2)

        self.chk_mem_enabled.toggled.connect(self.memory_toggled.emit)
        self.chk_private.toggled.connect(self.private_session_toggled.emit)
        self.cmb_retention.currentIndexChanged.connect(self._emit_retention)

        priv_row.addWidget(self.chk_mem_enabled)
        priv_row.addWidget(self.chk_private)
        priv_row.addWidget(QLabel("Default Retention:"))
        priv_row.addWidget(self.cmb_retention)
        priv_row.addStretch(1)
        lay.addLayout(priv_row)

        self.mem_table = QTableWidget(0, 5)
        self.mem_table.setHorizontalHeaderLabels(
            ["Memory ID", "Category", "Content (Secrets Masked)", "Retention", "Updated"]
        )
        self.mem_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.mem_table, stretch=1)

        summary_hdr = QLabel("Active Conversation Summary & Short-Term Context")
        summary_hdr.setObjectName("SectionHeading")
        self.txt_summary = QTextEdit()
        self.txt_summary.setReadOnly(True)
        self.txt_summary.setMaximumHeight(95)
        lay.addWidget(summary_hdr)
        lay.addWidget(self.txt_summary)
        return tab

    def _emit_retention(self, idx: int) -> None:
        days = {0: 30, 1: 90, 2: 365, 3: 3650}.get(idx, 365)
        self.retention_changed.emit(days)

    def refresh_memory_view(self) -> None:
        mem = self.backend.memory_manager
        if mem is None:
            self.mem_table.setRowCount(0)
            return
        query = self.mem_search.text().strip()
        if query:
            hits = mem.recall(query, limit=20, include_episodes=False, include_procedures=False)
            records = [h.record for h in hits if hasattr(h.record, "memory_id")]
        else:
            records = mem.list_memories(limit=50)

        self.mem_table.setRowCount(len(records))
        for r, rec in enumerate(records):
            self.mem_table.setItem(r, 0, QTableWidgetItem(rec.memory_id))
            self.mem_table.setItem(r, 1, QTableWidgetItem(rec.category))
            self.mem_table.setItem(r, 2, QTableWidgetItem(rec.content))
            self.mem_table.setItem(r, 3, QTableWidgetItem(rec.retention_policy))
            self.mem_table.setItem(r, 4, QTableWidgetItem(rec.updated_at[:19]))

        self.txt_summary.setPlainText(
            self.backend.orchestrator.context.summarize_turns()
            or "No rolling session summary recorded yet."
        )

    def _selected_memory_id(self) -> str:
        row = self.mem_table.currentRow()
        if row < 0:
            return ""
        item = self.mem_table.item(row, 0)
        return item.text().strip() if item else ""

    def _edit_selected_memory(self) -> None:
        mem_id = self._selected_memory_id()
        if not mem_id or self.backend.memory_manager is None:
            QMessageBox.information(self, "Edit Memory", "Select a memory row first.")
            return
        cur_item = self.mem_table.item(self.mem_table.currentRow(), 2)
        new_text, ok = QInputDialog.getText(
            self,
            "Update Authorized Memory",
            f"Edit memory {mem_id}:",
            text=(cur_item.text() if cur_item else ""),
        )
        if not ok or not new_text.strip():
            return
        res = self.backend.memory_manager.update_memory(mem_id, new_text.strip())
        if not res.get("ok"):
            QMessageBox.warning(self, "Memory Policy", str(res.get("message")))
        self.refresh_memory_view()

    def _delete_selected_memory(self) -> None:
        mem_id = self._selected_memory_id()
        if not mem_id or self.backend.memory_manager is None:
            QMessageBox.information(self, "Delete Memory", "Select a memory row first.")
            return
        self.backend.memory_manager.forget(memory_id=mem_id)
        self.refresh_memory_view()

    def _show_preferences(self) -> None:
        if self.backend.memory_manager is None:
            return
        prefs = self.backend.memory_manager.get_user_preferences()
        QMessageBox.information(self, "Saved User Preferences", json.dumps(prefs, indent=2))

    # ------------------------------------------------------------------
    # M7 Workflow Management Tab
    # ------------------------------------------------------------------

    def _build_workflow_tab(self) -> QWidget:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(12, 12, 12, 12)
        lay.setSpacing(10)

        self.obs_banner = QLabel("Workflow Observation: IDLE")
        self.obs_banner.setObjectName("MutedLabel")
        lay.addWidget(self.obs_banner)

        obs_row = QHBoxLayout()
        self.btn_start_obs = QPushButton("Start Authorized Observation")
        self.btn_start_obs.setObjectName("PrimaryBtn")
        self.btn_stop_obs = QPushButton("Stop & Extract")
        self.btn_wf_run = QPushButton("Run Selected")
        self.btn_wf_params = QPushButton("Edit Parameters / Run")
        self.btn_wf_versions = QPushButton("Versions & Rollback")
        self.btn_wf_history = QPushButton("Run History")
        self.btn_wf_delete = QPushButton("Delete Workflow")
        self.btn_wf_delete.setObjectName("DangerBtn")

        self.btn_start_obs.clicked.connect(self._start_observation)
        self.btn_stop_obs.clicked.connect(self._stop_and_save_observation)
        self.btn_wf_run.clicked.connect(self._run_selected_workflow)
        self.btn_wf_params.clicked.connect(self._run_with_parameters)
        self.btn_wf_versions.clicked.connect(self._versions_dialog)
        self.btn_wf_history.clicked.connect(self._history_dialog)
        self.btn_wf_delete.clicked.connect(self._delete_selected_workflow)

        for b in (
            self.btn_start_obs,
            self.btn_stop_obs,
            self.btn_wf_run,
            self.btn_wf_params,
            self.btn_wf_versions,
            self.btn_wf_history,
            self.btn_wf_delete,
        ):
            obs_row.addWidget(b)
        obs_row.addStretch(1)
        lay.addLayout(obs_row)

        self.wf_table = QTableWidget(0, 5)
        self.wf_table.setHorizontalHeaderLabels(
            ["Workflow ID", "Name", "Active Version", "Steps", "Success / Failure"]
        )
        self.wf_table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.wf_table, stretch=1)
        return tab

    def refresh_workflow_view(self, snap: dict) -> None:
        observing = bool(snap.get("workflow_observing"))
        if observing:
            self.obs_banner.setObjectName("ObservationBanner")
            self.obs_banner.setText("WORKFLOW OBSERVATION ACTIVE — Passwords/OTPs excluded; click Stop anytime.")
            self.obs_banner.style().unpolish(self.obs_banner)
            self.obs_banner.style().polish(self.obs_banner)
        else:
            self.obs_banner.setObjectName("MutedLabel")
            self.obs_banner.setText(f"Workflow Observation: {str(snap.get('workflow_obs_state', 'idle')).upper()}")
            self.obs_banner.style().unpolish(self.obs_banner)
            self.obs_banner.style().polish(self.obs_banner)

        workflows = self.backend.workflow_store.list_workflows(limit=100)
        self.wf_table.setRowCount(len(workflows))
        for r, wf in enumerate(workflows):
            self.wf_table.setItem(r, 0, QTableWidgetItem(wf.workflow_id))
            self.wf_table.setItem(r, 1, QTableWidgetItem(wf.name))
            self.wf_table.setItem(r, 2, QTableWidgetItem(f"v{wf.version} ({'Approved' if wf.approved else 'Draft'})"))
            self.wf_table.setItem(r, 3, QTableWidgetItem(", ".join(wf.required_tools)))
            self.wf_table.setItem(r, 4, QTableWidgetItem(f"{wf.success_count} ok / {wf.failure_count} fail"))

    def _selected_wf_id(self) -> str:
        row = self.wf_table.currentRow()
        if row < 0:
            return ""
        item = self.wf_table.item(row, 0)
        return item.text().strip() if item else ""

    def _start_observation(self) -> None:
        label, ok = QInputDialog.getText(
            self,
            "Consent to Observe Workflow",
            "AURIX will capture structured actions ONLY (no audio/video, passwords excluded).\nEnter workflow name:",
        )
        if not ok or not label.strip():
            return
        res = self.backend.workflow_observer.start_observation(label.strip(), confirmed=True)
        if not res.get("ok"):
            QMessageBox.warning(self, "Workflow Observer", str(res.get("message")))
        self.refresh_workflow_view(self.backend.build_dashboard_snapshot())

    def _stop_and_save_observation(self) -> None:
        self.backend.workflow_observer.stop_observation()
        sess = self.backend.workflow_observer.last_completed_session
        if sess and sess.actions:
            wf, warnings = self.backend.workflow_controller.extractor.extract_workflow(sess)
            if wf is not None:
                self.backend.workflow_store.save_workflow(wf)
                QMessageBox.information(self, "Workflow Saved", f"Saved '{wf.name}' ({wf.workflow_id}, v1).")
            else:
                QMessageBox.warning(self, "Extraction", " ".join(warnings))
        self.refresh_workflow_view(self.backend.build_dashboard_snapshot())

    def _run_selected_workflow(self) -> None:
        wf_id = self._selected_wf_id()
        if not wf_id:
            QMessageBox.information(self, "Run Workflow", "Select a workflow row first.")
            return
        self.run_workflow_requested.emit(wf_id, "{}")

    def _run_with_parameters(self) -> None:
        wf_id = self._selected_wf_id()
        if not wf_id:
            QMessageBox.information(self, "Workflow Parameters", "Select a workflow row first.")
            return
        wf = self.backend.workflow_store.get_workflow(wf_id)
        defaults = {p.name: p.default_value for p in wf.input_parameters} if wf else {}
        raw, ok = QInputDialog.getMultiLineText(
            self,
            f"Run '{wf.name if wf else wf_id}' with Parameters",
            "Edit JSON input parameters:",
            text=json.dumps(defaults, indent=2),
        )
        if not ok:
            return
        self.run_workflow_requested.emit(wf_id, raw.strip() or "{}")

    def _versions_dialog(self) -> None:
        wf_id = self._selected_wf_id()
        if not wf_id:
            return
        versions = self.backend.workflow_store.list_versions(wf_id)
        if not versions:
            return
        labels = [f"v{v.version} — {'ACTIVE' if v.is_active else ('Approved' if v.approved else 'Draft')} — {v.change_note}" for v in versions]
        choice, ok = QInputDialog.getItem(
            self,
            "Restore / Approve Workflow Version",
            "Select version to activate / restore:",
            labels,
            0,
            False,
        )
        if ok and choice:
            ver_num = int(choice.split()[0].lstrip("v"))
            self.backend.workflow_store.approve_and_activate_version(wf_id, ver_num)
            self.refresh_workflow_view(self.backend.build_dashboard_snapshot())

    def _history_dialog(self) -> None:
        wf_id = self._selected_wf_id()
        if not wf_id:
            return
        runs = self.backend.workflow_store.get_runs(wf_id, limit=10)
        QMessageBox.information(self, "Workflow Run History", json.dumps(runs, indent=2)[:3500])

    def _delete_selected_workflow(self) -> None:
        wf_id = self._selected_wf_id()
        if not wf_id:
            return
        self.backend.workflow_store.delete_workflow(wf_id)
        self.refresh_workflow_view(self.backend.build_dashboard_snapshot())
