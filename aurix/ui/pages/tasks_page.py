"""M8.3 / M5 Task Management Interface displaying plans, steps, retries, verification & controls."""

from __future__ import annotations

import json
import time

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


class TasksPage(QWidget):
    """Live M5 ExecutionPlan inspector and manual execution controls."""

    pause_requested = Signal()
    resume_requested = Signal()
    retry_requested = Signal()
    cancel_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._last_plan_dict: dict | None = None
        self._plan_started_at: float | None = None
        self._last_plan_id: str = ""

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        title = QLabel("Autonomous Task & Plan Execution")
        title.setObjectName("PageTitle")
        root.addWidget(title)

        header_card = QFrame()
        header_card.setObjectName("GlassCard")
        hc_lay = QVBoxLayout(header_card)
        hc_lay.setContentsMargins(14, 12, 14, 12)
        self.lbl_objective = QLabel("Objective: No active plan")
        self.lbl_objective.setStyleSheet("font-size: 15px; font-weight: 700; color: #E6F1FF;")
        self.lbl_objective.setWordWrap(True)
        self.lbl_meta = QLabel("Status: IDLE | Duration: — | Replans: 0")
        self.lbl_meta.setObjectName("MutedLabel")
        hc_lay.addWidget(self.lbl_objective)
        hc_lay.addWidget(self.lbl_meta)
        root.addWidget(header_card)

        ctrl_row = QHBoxLayout()
        self.btn_pause = QPushButton("Pause")
        self.btn_resume = QPushButton("Resume")
        self.btn_retry = QPushButton("Retry Safely")
        self.btn_cancel = QPushButton("Cancel Task")
        self.btn_cancel.setObjectName("DangerBtn")
        self.btn_inspect = QPushButton("Inspect Details")

        self.btn_pause.clicked.connect(self.pause_requested.emit)
        self.btn_resume.clicked.connect(self.resume_requested.emit)
        self.btn_retry.clicked.connect(self.retry_requested.emit)
        self.btn_cancel.clicked.connect(self.cancel_requested.emit)
        self.btn_inspect.clicked.connect(self._inspect_details)

        for b in (self.btn_pause, self.btn_resume, self.btn_retry, self.btn_cancel, self.btn_inspect):
            ctrl_row.addWidget(b)
        ctrl_row.addStretch(1)
        root.addLayout(ctrl_row)

        self.steps_table = QTableWidget(0, 6)
        self.steps_table.setHorizontalHeaderLabels(
            ["Step", "Description", "Tool", "Status", "Attempts", "Verification / Result"]
        )
        self.steps_table.horizontalHeader().setStretchLastSection(True)
        root.addWidget(self.steps_table, stretch=1)

    def _inspect_details(self) -> None:
        if not self._last_plan_dict:
            QMessageBox.information(self, "Task Details", "No active or recent ExecutionPlan to inspect.")
            return
        QMessageBox.information(
            self,
            f"Plan Details — {self._last_plan_dict.get('plan_id', '')}",
            json.dumps(self._last_plan_dict, indent=2, default=str)[:3500],
        )

    def update_plan(self, plan_dict: dict | None) -> None:
        self._last_plan_dict = plan_dict
        if not plan_dict:
            self.lbl_objective.setText("Objective: No active plan")
            self.lbl_meta.setText("Status: IDLE | Duration: — | Replans: 0")
            self.steps_table.setRowCount(0)
            self._last_plan_id = ""
            self._plan_started_at = None
            return

        pid = str(plan_dict.get("plan_id", ""))
        if pid != self._last_plan_id:
            self._last_plan_id = pid
            self._plan_started_at = time.monotonic()

        elapsed_str = f"{time.monotonic() - self._plan_started_at:.1f}s" if self._plan_started_at else "—"
        status = str(plan_dict.get("status", "")).upper()
        replans = int(plan_dict.get("replan_count", 0))
        self.lbl_objective.setText(f"Objective: {plan_dict.get('objective', '')}")
        self.lbl_meta.setText(f"Plan ID: {pid} | Status: {status} | Elapsed: {elapsed_str} | Replans: {replans}")

        steps = plan_dict.get("steps") or []
        self.steps_table.setRowCount(len(steps))
        for r, step in enumerate(steps):
            self.steps_table.setItem(r, 0, QTableWidgetItem(str(step.get("step_id", ""))))
            self.steps_table.setItem(r, 1, QTableWidgetItem(str(step.get("description", ""))))
            self.steps_table.setItem(r, 2, QTableWidgetItem(str(step.get("tool_name", ""))))
            self.steps_table.setItem(r, 3, QTableWidgetItem(str(step.get("status", "")).upper()))
            self.steps_table.setItem(r, 4, QTableWidgetItem(str(step.get("attempts", 0))))
            self.steps_table.setItem(r, 5, QTableWidgetItem(str(step.get("result_summary", ""))))
