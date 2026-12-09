"""M8.6 Dedicated Permission Center ensuring transparent user consent without bypassing backend policy."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)


class PermissionsPage(QWidget):
    """Displays pending high/medium-risk approvals with full action context and safe decision buttons."""

    decision_made = Signal(str, str)  # request_id, "approve" | "reject" | "cancel"

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        title = QLabel("Permission & Security Center")
        title.setObjectName("PageTitle")
        sub = QLabel(
            "Sensitive and consequential operations require explicit human approval before AURIX proceeds."
        )
        sub.setObjectName("MutedLabel")
        root.addWidget(title)
        root.addWidget(sub)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.container = QWidget()
        self.container.setObjectName("ScrollContainer")
        self.cards_layout = QVBoxLayout(self.container)
        self.cards_layout.setSpacing(10)
        self.cards_layout.addStretch(1)
        scroll.setWidget(self.container)
        root.addWidget(scroll, stretch=1)

    def refresh_approvals(self, pending: list) -> None:
        while self.cards_layout.count() > 1:
            item = self.cards_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.deleteLater()

        if not pending:
            empty = QFrame()
            empty.setObjectName("GlassCard")
            lay = QVBoxLayout(empty)
            lbl = QLabel("No pending approval requests. Backend security guardrails are active.")
            lbl.setObjectName("MutedLabel")
            lay.addWidget(lbl)
            self.cards_layout.insertWidget(0, empty)
            return

        for req in pending:
            card = QFrame()
            card.setObjectName("GlassCard")
            lay = QVBoxLayout(card)
            lay.setContentsMargins(14, 12, 14, 12)
            lay.setSpacing(6)

            hdr = QHBoxLayout()
            act_lbl = QLabel(f"Action: {req.requested_action}")
            act_lbl.setStyleSheet("font-size: 14px; font-weight: 700; color: #E6F1FF;")
            risk_color = "#EF4444" if req.risk_level == "HIGH" else "#F59E0B"
            risk_lbl = QLabel(f"RISK: {req.risk_level}")
            risk_lbl.setStyleSheet(f"color: {risk_color}; font-weight: 700;")
            hdr.addWidget(act_lbl)
            hdr.addStretch(1)
            hdr.addWidget(risk_lbl)
            lay.addLayout(hdr)

            lay.addWidget(QLabel(f"Resource / Application: {req.resource}"))
            lay.addWidget(QLabel(f"Reason: {req.reason}"))
            lay.addWidget(QLabel(f"Expected Consequences: {req.consequences}"))
            if req.context:
                ctx_lbl = QLabel(f"Task Context: {req.context}")
                ctx_lbl.setObjectName("MutedLabel")
                ctx_lbl.setWordWrap(True)
                lay.addWidget(ctx_lbl)

            btn_row = QHBoxLayout()
            b_app = QPushButton("Approve")
            b_app.setObjectName("PrimaryBtn")
            b_rej = QPushButton("Reject")
            b_can = QPushButton("Cancel Task")
            b_can.setObjectName("DangerBtn")

            rid = req.request_id
            b_app.clicked.connect(lambda _=False, r=rid: self.decision_made.emit(r, "approve"))
            b_rej.clicked.connect(lambda _=False, r=rid: self.decision_made.emit(r, "reject"))
            b_can.clicked.connect(lambda _=False, r=rid: self.decision_made.emit(r, "cancel"))

            btn_row.addWidget(b_app)
            btn_row.addWidget(b_rej)
            btn_row.addWidget(b_can)
            btn_row.addStretch(1)
            lay.addLayout(btn_row)
            self.cards_layout.insertWidget(self.cards_layout.count() - 1, card)
