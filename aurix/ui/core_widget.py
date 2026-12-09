"""M8.2 Animated Central AI Core Widget + QML Status Pill (with reduced-motion & minimize throttling)."""

from __future__ import annotations

import math
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QTimer, Qt, QUrl
from PySide6.QtGui import QColor, QConicalGradient, QFont, QLinearGradient, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from aurix.ui.events import CoreVisualState

try:
    from PySide6.QtQuickWidgets import QQuickWidget
except ImportError:  # pragma: no cover
    QQuickWidget = None  # type: ignore[assignment]


_STATE_COLORS: dict[CoreVisualState, tuple[str, str, str]] = {
    CoreVisualState.OFFLINE: ("#334155", "#1E293B", "Offline"),
    CoreVisualState.STANDBY: ("#0EA5E9", "#4C1D95", "Standby — Say 'Hey Aurix' or Ctrl+Alt+A"),
    CoreVisualState.LISTENING: ("#00F0FF", "#2563EB", "Listening"),
    CoreVisualState.THINKING: ("#38BDF8", "#8B5CF6", "Thinking"),
    CoreVisualState.SPEAKING: ("#8B5CF6", "#00F0FF", "Speaking"),
    CoreVisualState.EXECUTING: ("#10B981", "#00F0FF", "Executing Task"),
    CoreVisualState.LEARNING: ("#EC4899", "#8B5CF6", "Observing Workflow"),
    CoreVisualState.WAITING_FOR_APPROVAL: ("#F59E0B", "#EF4444", "Awaiting Approval"),
    CoreVisualState.INTERRUPTED: ("#F97316", "#F43F5E", "Interrupted"),
    CoreVisualState.MUTED: ("#64748B", "#334155", "Microphone Muted"),
    CoreVisualState.ERROR: ("#EF4444", "#991B1B", "Connection / Runtime Error"),
}


class AiCoreOrbWidget(QWidget):
    """Real-time audio-reactive futuristic neural core orb driven by actual AURIX backend states."""

    def __init__(self, parent: QWidget | None = None, *, compact: bool = False) -> None:
        super().__init__(parent)
        self.compact = compact
        self.state: CoreVisualState = CoreVisualState.STANDBY
        self.amplitude: float = 0.0
        self.reduced_motion: bool = False
        self.minimized: bool = False
        self._phase: float = 0.0

        min_side = 76 if compact else 188
        self.setMinimumSize(min_side, min_side)

        self._timer = QTimer(self)
        self._timer.setInterval(33)  # ~30 FPS default for crisp smoothness & low GPU load
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def set_backend_state(self, state: CoreVisualState, amplitude: float) -> None:
        self.state = state
        # Smooth real audio amplitude without fabricating activity in offline/muted/standby states
        if state in {CoreVisualState.LISTENING, CoreVisualState.SPEAKING, CoreVisualState.EXECUTING, CoreVisualState.LEARNING}:
            self.amplitude = max(0.0, min(1.0, float(amplitude)))
        else:
            self.amplitude = 0.0
        self.update()

    def set_reduced_motion(self, reduced: bool, quality: str = "high") -> None:
        self.reduced_motion = bool(reduced) or quality == "reduced"
        if self.reduced_motion:
            self._timer.setInterval(120)
        elif quality == "balanced":
            self._timer.setInterval(50)
        else:
            self._timer.setInterval(33)
        self._sync_timer_active()
        self.update()

    def set_minimized(self, minimized: bool) -> None:
        self.minimized = bool(minimized)
        self._sync_timer_active()

    def _sync_timer_active(self) -> None:
        if self.minimized or self.state == CoreVisualState.OFFLINE:
            if self._timer.isActive():
                self._timer.stop()
        else:
            if not self._timer.isActive():
                self._timer.start()

    def _tick(self) -> None:
        speed = 0.03 if self.state == CoreVisualState.STANDBY else (0.09 if self.state in {CoreVisualState.THINKING, CoreVisualState.EXECUTING, CoreVisualState.SPEAKING} else 0.05)
        if not self.reduced_motion:
            self._phase = (self._phase + speed) % (2.0 * math.pi)
        self.update()

    def paintEvent(self, _event) -> None:  # type: ignore[override]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        w, h = float(self.width()), float(self.height())
        side = min(w, h)
        cx, cy = w / 2.0, h / 2.0

        c1_hex, c2_hex, label = _STATE_COLORS.get(
            self.state, ("#00F0FF", "#8B5CF6", self.state.value)
        )
        c1 = QColor(c1_hex)
        c2 = QColor(c2_hex)

        breath = 0.0 if self.reduced_motion else 0.035 * math.sin(self._phase * 2.0)
        amp_scale = 0.0 if self.reduced_motion else (0.14 * self.amplitude)
        base_r = side * (0.31 + breath + amp_scale)

        # Outer aura glow
        aura = QRadialGradient(QPointF(cx, cy), base_r * 1.65)
        aura_c1 = QColor(c1)
        aura_c1.setAlpha(72 if self.state != CoreVisualState.OFFLINE else 28)
        aura.setColorAt(0.0, aura_c1)
        aura.setColorAt(0.65, QColor(c2.red(), c2.green(), c2.blue(), 26))
        aura.setColorAt(1.0, QColor(5, 7, 13, 0))
        painter.setBrush(aura)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(cx, cy), base_r * 1.65, base_r * 1.65)

        # Rotating outer orbital ring
        ring_r = base_r * 1.24
        conic = QConicalGradient(QPointF(cx, cy), math.degrees(self._phase))
        conic.setColorAt(0.0, c1)
        conic.setColorAt(0.5, c2)
        conic.setColorAt(1.0, c1)
        ring_pen = QPen()
        ring_pen.setBrush(conic)
        ring_pen.setWidthF(2.5 if self.compact else 3.8)
        painter.setPen(ring_pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        arc_rect = QRectF(cx - ring_r, cy - ring_r, ring_r * 2.0, ring_r * 2.0)
        painter.drawArc(arc_rect, int(math.degrees(self._phase) * 16), 270 * 16)

        # Inner neural pulse ring
        if not self.compact:
            inner_r = base_r * 1.04
            pen2 = QPen(QColor(c2.red(), c2.green(), c2.blue(), 170), 1.8, Qt.PenStyle.DashLine)
            painter.setPen(pen2)
            painter.drawEllipse(QPointF(cx, cy), inner_r, inner_r)

        # Core sphere
        core_grad = QLinearGradient(cx - base_r, cy - base_r, cx + base_r, cy + base_r)
        core_grad.setColorAt(0.0, QColor(12, 20, 38))
        core_grad.setColorAt(0.5, QColor(c1.red(), c1.green(), c1.blue(), 110))
        core_grad.setColorAt(1.0, QColor(c2.red(), c2.green(), c2.blue(), 125))
        painter.setBrush(core_grad)
        painter.setPen(QPen(c1, 1.5))
        painter.drawEllipse(QPointF(cx, cy), base_r * 0.86, base_r * 0.86)

        # Crisp center label
        if not self.compact:
            painter.setPen(QColor("#E6F1FF"))
            font = QFont("Segoe UI", 9, QFont.Weight.Bold)
            painter.setFont(font)
            painter.drawText(
                QRectF(cx - base_r * 0.8, cy - 16, base_r * 1.6, 32),
                Qt.AlignmentFlag.AlignCenter,
                self.state.value,
            )


class QmlCoreStatusPill(QWidget):
    """Qt Quick/QML status component with automatic safe fallback when RHI/GL is unavailable."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setFixedSize(224, 48)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self._qml_widget = None
        self._fallback_label: QLabel | None = None

        qml_path = Path(__file__).resolve().parent / "qml" / "AiCoreStatus.qml"
        if QQuickWidget is not None and qml_path.is_file():
            try:
                qw = QQuickWidget(self)
                qw.setResizeMode(QQuickWidget.ResizeMode.SizeRootObjectToView)
                qw.setAttribute(Qt.WidgetAttribute.WA_AlwaysStackOnTop, False)
                qw.setClearColor(QColor("#05070D"))
                qw.setSource(QUrl.fromLocalFile(str(qml_path)))
                if qw.status() == QQuickWidget.Status.Ready:
                    self._qml_widget = qw
                    layout.addWidget(qw)
                    return
                qw.deleteLater()
            except Exception:
                pass

        lbl = QLabel("AURIX • STANDBY", self)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setStyleSheet(
            "background-color: #111829; border: 1px solid #00F0FF; border-radius: 18px; "
            "color: #E6F1FF; font-weight: 700; font-size: 11px; padding: 6px 12px;"
        )
        self._fallback_label = lbl
        layout.addWidget(lbl)

    def update_state(self, state: CoreVisualState, amplitude: float, reduced_motion: bool) -> None:
        if self._qml_widget is not None:
            root = self._qml_widget.rootObject()
            if root is not None:
                root.setProperty("stateName", state.value)
                root.setProperty("amplitude", float(amplitude))
                root.setProperty("reducedMotion", bool(reduced_motion))
        elif self._fallback_label is not None:
            self._fallback_label.setText(f"AURIX • {state.value}")
