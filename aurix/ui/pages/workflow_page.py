"""Dedicated M10 Workflow Manager Page for M7 consented observation, execution, and versioning."""

from __future__ import annotations

import json

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


class WorkflowManagerPage(QWidget):
    """GUI manager for M7 authorized workflow demonstrations, runs, and rollback."""

    run_workflow_requested = Signal(str, str)

    def __init__(self, backend, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.backend = backend

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        title = QLabel("Workflow Manager (M7)")
        title.setObjectName("PageTitle")
        sub = QLabel("Observe consented demonstrations, approve reusable workflows, parameterize runs, and roll back versions.")
        sub.setObjectName("MutedLabel")
        lay.addWidget(title)
        lay.addWidget(sub)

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
        labels = [
            f"v{v.version} — {'ACTIVE' if v.is_active else ('Approved' if v.approved else 'Draft')} — {v.change_note}"
            for v in versions
        ]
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
