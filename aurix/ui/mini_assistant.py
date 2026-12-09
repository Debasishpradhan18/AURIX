"""M8.7 Optional compact Floating Mini Assistant window with drag & position persistence."""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt, Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from aurix.ui.core_widget import AiCoreOrbWidget
from aurix.ui.events import CoreVisualState


class MiniAssistantWindow(QWidget):
    """Draggable, compact always-on-top mini assistant reflecting live AURIX state."""

    activate_requested = Signal()
    mic_toggled = Signal()
    stop_requested = Signal()
    expand_requested = Signal()
    position_changed = Signal(int, int)

    def __init__(self, *, always_on_top: bool = True, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._drag_offset: QPoint | None = None
        self._always_on_top = bool(always_on_top)
        self._apply_window_flags()

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedSize(430, 134)

        card = QFrame(self)
        card.setObjectName("MiniCard")
        card.setStyleSheet(
            """
            QFrame#MiniCard {
                background-color: rgba(11, 16, 27, 238);
                border: 1px solid #00F0FF;
                border-radius: 18px;
            }
            QLabel { color: #E6F1FF; background: transparent; }
            QPushButton {
                background-color: #152038; color: #E6F1FF;
                border: 1px solid #263859; border-radius: 8px;
                padding: 4px 8px; font-size: 11px; font-weight: 600;
            }
            QPushButton:hover { border-color: #00F0FF; }
            QPushButton#StopBtn { border-color: #EF4444; color: #FCA5A5; }
            """
        )

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)

        root = QHBoxLayout(card)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(12)

        self.orb = AiCoreOrbWidget(card, compact=True)
        root.addWidget(self.orb)

        right = QVBoxLayout()
        right.setSpacing(4)

        top_row = QHBoxLayout()
        self.status_label = QLabel("STANDBY", card)
        self.status_label.setStyleSheet("font-weight: 700; color: #00F0FF; font-size: 12px;")
        self.task_label = QLabel("No active task", card)
        self.task_label.setStyleSheet("color: #8FA3C7; font-size: 11px;")
        top_row.addWidget(self.status_label)
        top_row.addStretch(1)
        top_row.addWidget(self.task_label)
        right.addLayout(top_row)

        self.reply_label = QLabel("Ready in local standby.", card)
        self.reply_label.setWordWrap(True)
        self.reply_label.setMaximumHeight(36)
        self.reply_label.setStyleSheet("font-size: 11px; color: #CBD5E1;")
        right.addWidget(self.reply_label)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.btn_wake = QPushButton("Talk", card)
        self.btn_mic = QPushButton("Mic", card)
        self.btn_stop = QPushButton("Stop", card)
        self.btn_stop.setObjectName("StopBtn")
        self.btn_expand = QPushButton("Expand", card)
        self.btn_hide = QPushButton("Hide", card)

        self.btn_wake.clicked.connect(self.activate_requested.emit)
        self.btn_mic.clicked.connect(self.mic_toggled.emit)
        self.btn_stop.clicked.connect(self.stop_requested.emit)
        self.btn_expand.clicked.connect(self.expand_requested.emit)
        self.btn_hide.clicked.connect(self.hide)

        for b in (self.btn_wake, self.btn_mic, self.btn_stop, self.btn_expand, self.btn_hide):
            btn_row.addWidget(b)
        right.addLayout(btn_row)
        root.addLayout(right, stretch=1)

    def _apply_window_flags(self) -> None:
        flags = Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
        if self._always_on_top:
            flags |= Qt.WindowType.WindowStaysOnTopHint
        self.setWindowFlags(flags)

    def set_always_on_top(self, on_top: bool) -> None:
        was_visible = self.isVisible()
        self._always_on_top = bool(on_top)
        self._apply_window_flags()
        if was_visible:
            self.show()

    def update_snapshot(self, snap: dict) -> None:
        state: CoreVisualState = snap["core_state"]
        self.orb.set_backend_state(state, float(snap.get("amplitude", 0.0)))
        self.status_label.setText(state.value)
        plan = snap.get("active_plan")
        self.task_label.setText(plan.get("status", "active").upper() if plan else "Idle")
        reply = str(snap.get("latest_reply", "")).strip()
        self.reply_label.setText((reply[:90] + "...") if len(reply) > 90 else reply)
        self.btn_mic.setText("Unmute" if snap.get("muted") else "Mute")

    def mousePressEvent(self, event) -> None:  # type: ignore[override]
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()

    def mouseMoveEvent(self, event) -> None:  # type: ignore[override]
        if self._drag_offset is not None and (event.buttons() & Qt.MouseButton.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()

    def mouseReleaseEvent(self, event) -> None:  # type: ignore[override]
        if self._drag_offset is not None:
            self._drag_offset = None
            pos = self.pos()
            self.position_changed.emit(pos.x(), pos.y())
        super().mouseReleaseEvent(event)
