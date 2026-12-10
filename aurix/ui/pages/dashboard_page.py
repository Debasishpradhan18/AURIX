"""M8.2 Dashboard Page: real-time AI Core orb, system telemetry, session, tools, memory & workflow status."""

from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from aurix.ui.core_widget import AiCoreOrbWidget, QmlCoreStatusPill
from aurix.ui.events import CoreVisualState


def _make_card(title: str) -> tuple[QFrame, QLabel]:
    card = QFrame()
    card.setObjectName("GlassCard")
    lay = QVBoxLayout(card)
    lay.setContentsMargins(14, 12, 14, 12)
    lay.setSpacing(4)
    hdr = QLabel(title)
    hdr.setObjectName("MutedLabel")
    val = QLabel("—")
    val.setStyleSheet("font-size: 16px; font-weight: 700; color: #E6F1FF;")
    val.setWordWrap(True)
    lay.addWidget(hdr)
    lay.addWidget(val)
    return card, val


class DashboardPage(QWidget):
    """Operational telemetry & live status hub backed by real AURIX data."""

    activate_clicked = Signal()
    mic_toggle_clicked = Signal()
    stop_clicked = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        container = QWidget()
        container.setObjectName("ScrollContainer")
        root = QVBoxLayout(container)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(14)

        # Header + QML Status Pill
        top = QHBoxLayout()
        title_box = QVBoxLayout()
        title = QLabel("AURIX Command Center")
        title.setObjectName("PageTitle")
        sub = QLabel("Real-time telemetry, autonomous execution, and local wake-word standby")
        sub.setObjectName("MutedLabel")
        title_box.addWidget(title)
        title_box.addWidget(sub)
        top.addLayout(title_box)
        top.addStretch(1)
        self.qml_pill = QmlCoreStatusPill()
        top.addWidget(self.qml_pill)
        root.addLayout(top)

        # Hero Card: Animated Central AI Core + Quick Action Buttons
        hero = QFrame()
        hero.setObjectName("GlassCard")
        hero_lay = QHBoxLayout(hero)
        hero_lay.setContentsMargins(18, 16, 18, 16)
        hero_lay.setSpacing(20)

        self.core_orb = AiCoreOrbWidget(hero)
        hero_lay.addWidget(self.core_orb)

        info_col = QVBoxLayout()
        self.hero_state_lbl = QLabel("STANDBY")
        self.hero_state_lbl.setStyleSheet("font-size: 22px; font-weight: 700; color: #00F0FF;")
        self.hero_reply_lbl = QLabel("Say 'Hey Aurix' or press Activate / Ctrl+Alt+A to begin.")
        self.hero_reply_lbl.setWordWrap(True)
        self.hero_reply_lbl.setStyleSheet("font-size: 13px; color: #CBD5E1;")
        self.hero_session_lbl = QLabel("Session: —")
        self.hero_session_lbl.setObjectName("MutedLabel")

        btn_row = QHBoxLayout()
        self.btn_activate = QPushButton("Activate")
        self.btn_activate.setObjectName("PrimaryBtn")
        self.btn_mic = QPushButton("Toggle Mic")
        self.btn_stop = QPushButton("Emergency Stop")
        self.btn_stop.setObjectName("DangerBtn")

        self.btn_activate.clicked.connect(self.activate_clicked.emit)
        self.btn_mic.clicked.connect(self.mic_toggle_clicked.emit)
        self.btn_stop.clicked.connect(self.stop_clicked.emit)

        btn_row.addWidget(self.btn_activate)
        btn_row.addWidget(self.btn_mic)
        btn_row.addWidget(self.btn_stop)
        btn_row.addStretch(1)

        info_col.addWidget(self.hero_state_lbl)
        info_col.addWidget(self.hero_reply_lbl)
        info_col.addWidget(self.hero_session_lbl)
        info_col.addStretch(1)
        info_col.addLayout(btn_row)
        hero_lay.addLayout(info_col, stretch=1)
        root.addWidget(hero)

        # Metric Grid (factual backend metrics only)
        grid = QGridLayout()
        grid.setSpacing(10)
        c_conn, self.val_conn = _make_card("AI Connection")
        c_mic, self.val_mic = _make_card("Microphone")
        c_tools, self.val_tools = _make_card("Registered Tools")
        c_mem, self.val_mem = _make_card("Memory (M6)")
        c_wf, self.val_wf = _make_card("Workflows (M7)")
        c_perm, self.val_perm = _make_card("Approvals Pending")

        grid.addWidget(c_conn, 0, 0)
        grid.addWidget(c_mic, 0, 1)
        grid.addWidget(c_tools, 0, 2)
        grid.addWidget(c_mem, 1, 0)
        grid.addWidget(c_wf, 1, 1)
        grid.addWidget(c_perm, 1, 2)
        root.addLayout(grid)

        # CPU / RAM Telemetry Bars
        perf_card = QFrame()
        perf_card.setObjectName("GlassCard")
        perf_lay = QGridLayout(perf_card)
        perf_lay.setContentsMargins(14, 12, 14, 12)
        self.lbl_cpu = QLabel("System CPU: 0%")
        self.bar_cpu = QProgressBar()
        self.bar_cpu.setRange(0, 100)
        self.lbl_ram = QLabel("System RAM: 0% | App RSS: 0 MB")
        self.bar_ram = QProgressBar()
        self.bar_ram.setRange(0, 100)
        perf_lay.addWidget(self.lbl_cpu, 0, 0)
        perf_lay.addWidget(self.bar_cpu, 0, 1)
        perf_lay.addWidget(self.lbl_ram, 1, 0)
        perf_lay.addWidget(self.bar_ram, 1, 1)
        root.addWidget(perf_card)

        # Active / Completed / Failed task lists
        tasks_row = QHBoxLayout()
        tasks_row.setSpacing(10)

        col1 = QFrame()
        col1.setObjectName("GlassCard")
        l1 = QVBoxLayout(col1)
        h1 = QLabel("Active & Recent Completed Tasks")
        h1.setObjectName("SectionHeading")
        self.list_completed = QListWidget()
        self.list_completed.setMinimumHeight(110)
        l1.addWidget(h1)
        l1.addWidget(self.list_completed)

        col2 = QFrame()
        col2.setObjectName("GlassCard")
        l2 = QVBoxLayout(col2)
        h2 = QLabel("Failed / Attention Tasks")
        h2.setObjectName("SectionHeading")
        self.list_failed = QListWidget()
        self.list_failed.setMinimumHeight(110)
        l2.addWidget(h2)
        l2.addWidget(self.list_failed)

        tasks_row.addWidget(col1)
        tasks_row.addWidget(col2)
        root.addLayout(tasks_row)

        scroll.setWidget(container)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)

    def update_snapshot(self, snap: dict, *, reduced_motion: bool = False) -> None:
        state: CoreVisualState = snap["core_state"]
        amp = float(snap.get("amplitude", 0.0))
        self.core_orb.set_backend_state(state, amp)
        self.qml_pill.update_state(state, amp, reduced_motion)

        self.hero_state_lbl.setText(state.value)
        self.hero_reply_lbl.setText(str(snap.get("latest_reply", "")))
        self.hero_session_lbl.setText(
            f"Session: {snap.get('session_id')} | Uptime: {snap.get('uptime_seconds', 0)}s"
        )
        self.val_conn.setText(str(snap.get("connection_status", "Offline")))
        self.val_mic.setText(str(snap.get("mic_status", "Unknown")))
        self.val_tools.setText(f"{snap.get('tool_count', 0)} Verified Tools")
        mem_status = (
            f"Active ({snap.get('memory_count', 0)} records)"
            if snap.get("memory_enabled")
            else ("Private Session" if snap.get("private_session") else "Disabled")
        )
        self.val_mem.setText(mem_status)
        wf_obs = " | OBSERVING ACTIVE" if snap.get("workflow_observing") else ""
        self.val_wf.setText(f"{snap.get('workflow_count', 0)} Saved{wf_obs}")
        self.val_perm.setText(str(snap.get("pending_approval_count", 0)))

        cpu = int(round(float(snap.get("cpu_percent", 0.0))))
        ram = int(round(float(snap.get("ram_percent", 0.0))))
        app_mb = snap.get("app_ram_mb", 0.0)
        health_str = str(snap.get("health_status", "healthy")).upper()
        self.lbl_cpu.setText(f"Health: {health_str} | System CPU: {cpu}%")
        self.bar_cpu.setValue(max(0, min(100, cpu)))
        self.lbl_ram.setText(f"System RAM: {ram}% | AURIX RSS: {app_mb} MB")
        self.bar_ram.setValue(max(0, min(100, ram)))

        self.list_completed.clear()
        active_plan = snap.get("active_plan")
        if active_plan:
            self.list_completed.addItem(
                f"[ACTIVE | {active_plan.get('status', '').upper()}] {active_plan.get('objective', '')}"
            )
        for t in snap.get("completed_tasks", []):
            self.list_completed.addItem(f"[DONE] {t.get('objective')}: {t.get('message', '')[:90]}")

        self.list_failed.clear()
        for t in snap.get("failed_tasks", []):
            self.list_failed.addItem(f"[FAILED] {t.get('objective')}: {t.get('message', '')[:90]}")
        if snap.get("last_error"):
            self.list_failed.addItem(f"[SYSTEM ERROR] {snap.get('last_error')}")
