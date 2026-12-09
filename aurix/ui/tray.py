"""M8.3 System Tray integration for background AURIX operation and quick controls."""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt, Signal
from PySide6.QtGui import QAction, QColor, QIcon, QPainter, QPixmap, QRadialGradient
from PySide6.QtWidgets import QMenu, QSystemTrayIcon, QWidget


def build_tray_icon() -> QIcon:
    """Render a crisp futuristic cyan/violet AURIX orb icon in memory."""
    pm = QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QPainter(pm)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    grad = QRadialGradient(QPointF(32, 32), 28)
    grad.setColorAt(0.0, QColor("#00F0FF"))
    grad.setColorAt(0.55, QColor("#8B5CF6"))
    grad.setColorAt(1.0, QColor(5, 7, 13, 255))
    p.setBrush(grad)
    p.setPen(QColor("#00F0FF"))
    p.drawEllipse(6, 6, 52, 52)
    p.end()
    return QIcon(pm)


class AurixTrayController(QSystemTrayIcon):
    """Windows system tray menu giving background status and immediate local controls."""

    restore_requested = Signal()
    start_conversation_requested = Signal()
    toggle_mic_requested = Signal()
    stop_task_requested = Signal()
    toggle_mini_requested = Signal()
    exit_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(build_tray_icon(), parent)
        self.setToolTip("AURIX — Standby")

        self._menu = QMenu(parent)
        self.act_status = QAction("Status: Standby", self._menu)
        self.act_status.setEnabled(False)
        self.act_restore = QAction("Restore AURIX Window", self._menu)
        self.act_start = QAction("Start Conversation (Ctrl+Alt+A)", self._menu)
        self.act_mic = QAction("Toggle Microphone (Ctrl+Alt+M)", self._menu)
        self.act_stop = QAction("Emergency Stop Task (Ctrl+Alt+S)", self._menu)
        self.act_mini = QAction("Show/Hide Mini Assistant", self._menu)
        self.act_exit = QAction("Exit AURIX", self._menu)

        self._menu.addAction(self.act_status)
        self._menu.addSeparator()
        self._menu.addAction(self.act_restore)
        self._menu.addAction(self.act_start)
        self._menu.addAction(self.act_mic)
        self._menu.addAction(self.act_stop)
        self._menu.addAction(self.act_mini)
        self._menu.addSeparator()
        self._menu.addAction(self.act_exit)
        self.setContextMenu(self._menu)

        self.act_restore.triggered.connect(self.restore_requested.emit)
        self.act_start.triggered.connect(self.start_conversation_requested.emit)
        self.act_mic.triggered.connect(self.toggle_mic_requested.emit)
        self.act_stop.triggered.connect(self.stop_task_requested.emit)
        self.act_mini.triggered.connect(self.toggle_mini_requested.emit)
        self.act_exit.triggered.connect(self.exit_requested.emit)
        self.activated.connect(self._on_activated)

    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason in {
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        }:
            self.restore_requested.emit()

    def update_status(self, state_label: str, mic_status: str) -> None:
        text = f"Status: {state_label} | Mic: {mic_status}"
        self.act_status.setText(text)
        self.setToolTip(f"AURIX — {text}")
