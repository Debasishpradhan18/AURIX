"""M10 System Health Page: live M9 telemetry, online/offline capabilities, recovery patterns & checkpoints."""

from __future__ import annotations

from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)


def _health_card(title: str) -> tuple[QFrame, QLabel]:
    card = QFrame()
    card.setObjectName("GlassCard")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(12, 10, 12, 10)
    hdr = QLabel(title)
    hdr.setObjectName("MutedLabel")
    val = QLabel("—")
    val.setStyleSheet("font-size: 14px; font-weight: 700; color: #E6F1FF;")
    val.setWordWrap(True)
    lay.addWidget(hdr)
    lay.addWidget(val)
    return card, val


class SystemHealthPage(QWidget):
    """Displays real M9 system health, probes, checkpoints, and Online/Offline feature separation."""

    def __init__(self, backend, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.backend = backend

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        hdr = QHBoxLayout()
        title_box = QVBoxLayout()
        title = QLabel("System Health & Diagnostics (M9)")
        title.setObjectName("PageTitle")
        sub = QLabel("Real-time runtime probes, recovery telemetry, checkpoints, and Online/Offline mode matrix.")
        sub.setObjectName("MutedLabel")
        title_box.addWidget(title)
        title_box.addWidget(sub)
        hdr.addLayout(title_box)
        hdr.addStretch(1)
        self.btn_rollback = QPushButton("Rollback Latest Checkpoint")
        self.btn_rollback.clicked.connect(self._rollback_latest)
        hdr.addWidget(self.btn_rollback)
        lay.addLayout(hdr)

        grid = QGridLayout()
        grid.setSpacing(10)
        c1, self.val_overall = _health_card("Health Status")
        c2, self.val_cpu_ram = _health_card("CPU / System RAM")
        c3, self.val_rss_disk = _health_card("AURIX RSS / Disk Free")
        c4, self.val_probes = _health_card("Subsystems (Audio / DB / Live)")
        c5, self.val_mode = _health_card("Operating Mode")
        c6, self.val_crash = _health_card("Crash Diagnostics Folder")
        for i, card in enumerate((c1, c2, c3, c4, c5, c6)):
            grid.addWidget(card, i // 3, i % 3)
        lay.addLayout(grid)

        mode_card = QFrame()
        mode_card.setObjectName("GlassCard")
        m_lay = QVBoxLayout(mode_card)
        m_lay.setContentsMargins(12, 10, 12, 10)
        m_hdr = QLabel("Online vs Offline Mode Boundaries (Never Simulates Offline AI)")
        m_hdr.setObjectName("SectionHeading")
        self.lbl_mode_matrix = QLabel(
            "Online Mode: Gemini Live conversation, cloud planning/reasoning, web research, YouTube playback, multimodal screen vision.\n"
            "Offline Mode: Local app discovery/launch, window switching, local file/folder/Excel/document tools, M6 SQLite memory, local wake word, M9 health & checkpoints."
        )
        self.lbl_mode_matrix.setWordWrap(True)
        self.lbl_mode_matrix.setObjectName("MutedLabel")
        m_lay.addWidget(m_hdr)
        m_lay.addWidget(self.lbl_mode_matrix)
        lay.addWidget(mode_card)

        rec_hdr = QLabel("Recent M9 Recovery & Self-Correction Events")
        rec_hdr.setObjectName("SectionHeading")
        lay.addWidget(rec_hdr)

        self.rec_table = QTableWidget(0, 6)
        self.rec_table.setHorizontalHeaderLabels(
            ["Time", "Category", "Tool", "Root Cause", "Strategy", "Result"]
        )
        self.rec_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.rec_table, stretch=1)

    def refresh_health(self, snap: dict) -> None:
        details = snap.get("health_details") or {}
        status = str(details.get("status", snap.get("health_status", "healthy"))).upper()
        warnings = details.get("warnings") or snap.get("health_warnings") or []
        self.val_overall.setText(f"{status}" + (f" ({len(warnings)} warning)" if warnings else " (Nominal)"))
        self.val_cpu_ram.setText(
            f"CPU {details.get('cpu_percent', snap.get('cpu_percent', 0.0)):.1f}%  |  "
            f"RAM {details.get('ram_percent', snap.get('ram_percent', 0.0)):.1f}%"
        )
        self.val_rss_disk.setText(
            f"Process {details.get('app_rss_mb', snap.get('app_ram_mb', 0.0)):.1f} MB  |  "
            f"Disk {details.get('disk_free_gb', 0.0):.1f} GB free"
        )
        self.val_probes.setText(
            f"Audio={'OK' if details.get('audio_ok') else 'IDLE/OFF'} | "
            f"DB={'OK' if details.get('db_ok', True) else 'ERR'} | "
            f"Live={'ON' if details.get('live_connected') else 'OFF'}"
        )
        self.val_mode.setText(f"{snap.get('operating_mode', 'Standby')} | Checkpoints: {snap.get('checkpoint_count', 0)}")
        self.val_crash.setText(str(snap.get("crash_reports_dir", "workspace/crash_reports")))

        events = snap.get("recovery_events") or []
        self.rec_table.setRowCount(len(events))
        for r, ev in enumerate(events):
            self.rec_table.setItem(r, 0, QTableWidgetItem(str(ev.get("created_at", ""))[:19]))
            self.rec_table.setItem(r, 1, QTableWidgetItem(str(ev.get("category", ""))))
            self.rec_table.setItem(r, 2, QTableWidgetItem(str(ev.get("tool_name", ""))))
            self.rec_table.setItem(r, 3, QTableWidgetItem(str(ev.get("root_cause", ""))))
            self.rec_table.setItem(r, 4, QTableWidgetItem(str(ev.get("recovery_strategy", ""))))
            self.rec_table.setItem(r, 5, QTableWidgetItem("Recovered" if ev.get("success") else "Failed"))

    def _rollback_latest(self) -> None:
        plan = self.backend.orchestrator.context.active_plan
        cp = (
            self.backend.recovery_controller.checkpoint_manager.get_latest_checkpoint(plan.plan_id)
            if plan is not None
            else None
        )
        if cp is None:
            QMessageBox.information(self, "Checkpoint Rollback", "No active checkpoint is available to roll back.")
            return
        fut = self.backend.submit_coro(
            self.backend.recovery_controller.rollback_task_checkpoint(
                checkpoint_id=cp.checkpoint_id,
                action_id="ui-rollback",
            )
        )
        res = fut.result(timeout=5.0)
        QMessageBox.information(self, "Checkpoint Rollback", res.message)
