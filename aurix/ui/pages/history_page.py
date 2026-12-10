"""M10 Activity History Page displaying real task episodes, workflow runs, and completed/failed operations."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


class ActivityHistoryPage(QWidget):
    """Unified audit view of factual session tasks, M6 episodic logs, and M7 workflow runs."""

    def __init__(self, backend, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.backend = backend

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        hdr = QHBoxLayout()
        title_box = QVBoxLayout()
        title = QLabel("Activity History")
        title.setObjectName("PageTitle")
        sub = QLabel("Factual log of completed tasks, failures, M6 episodic records, and M7 workflow runs.")
        sub.setObjectName("MutedLabel")
        title_box.addWidget(title)
        title_box.addWidget(sub)
        hdr.addLayout(title_box)
        hdr.addStretch(1)
        self.btn_refresh = QPushButton("Refresh History")
        self.btn_refresh.clicked.connect(lambda: self.refresh_history(self.backend.build_dashboard_snapshot()))
        hdr.addWidget(self.btn_refresh)
        lay.addLayout(hdr)

        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Timestamp", "Source", "Objective / Action", "Outcome", "Summary"])
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.table, stretch=1)

    def refresh_history(self, snap: dict) -> None:
        rows: list[tuple[str, str, str, str, str]] = []

        for item in snap.get("completed_tasks") or []:
            rows.append(("Current Session", "Orchestrator", str(item.get("objective", "")), "COMPLETED", str(item.get("message", ""))))
        for item in snap.get("failed_tasks") or []:
            rows.append(("Current Session", "Orchestrator", str(item.get("objective", "")), "FAILED", str(item.get("message", ""))))
        for ep in snap.get("recent_episodes") or []:
            rows.append((
                str(ep.get("created_at", ""))[:19],
                "M6 Episodic",
                str(ep.get("objective", "")),
                str(ep.get("outcome", "")).upper(),
                str(ep.get("summary", "")),
            ))
        for wf in self.backend.workflow_store.list_workflows(limit=25):
            for run in self.backend.workflow_store.get_runs(wf.workflow_id, limit=5):
                rows.append((
                    str(run.get("started_at", ""))[:19],
                    f"M7 Workflow ({wf.name})",
                    wf.name,
                    str(run.get("status", "")).upper(),
                    str(run.get("message", "")),
                ))

        self.table.setRowCount(len(rows))
        for r, vals in enumerate(rows):
            for c, val in enumerate(vals):
                self.table.setItem(r, c, QTableWidgetItem(val))
