"""M10 About AURIX Page displaying verified version, mission, architecture, and privacy summary."""

from __future__ import annotations

import platform
import sys

from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget

from aurix import __app_name__, __full_name__, __tagline__, __version__


class AboutPage(QWidget):
    """About AURIX AI 1.0.0 — system capabilities, architecture, and security notice."""

    def __init__(self, backend, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.backend = backend

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        title = QLabel(f"{__app_name__} v{__version__}")
        title.setObjectName("PageTitle")
        sub = QLabel(f"{__full_name__} — {__tagline__}")
        sub.setObjectName("MutedLabel")
        lay.addWidget(title)
        lay.addWidget(sub)

        card = QFrame()
        card.setObjectName("GlassCard")
        c_lay = QVBoxLayout(card)
        c_lay.setContentsMargins(16, 16, 16, 16)
        c_lay.setSpacing(8)

        info = QLabel(
            f"<b>Mission:</b> Beyond Assistance. Into Action. You speak. Aurix executes.<br><br>"
            f"<b>Version:</b> {__version__}<br>"
            f"<b>Platform:</b> {platform.system()} {platform.release()} ({platform.machine()})<br>"
            f"<b>Python Runtime:</b> {sys.version.split()[0]}<br>"
            f"<b>Registered Tools:</b> {len(backend.registry.tool_names)} typed, allowlisted tools<br><br>"
            "<b>Implemented Milestones (M0–M10):</b><br>"
            "• Voice Intelligence & Gemini Live Streaming + Local 'Hey Aurix' Wake Word Standby<br>"
            "• Windows App Discovery (Win32, Store AppUserModelID, Start Menu, Registry)<br>"
            "• Playwright Browser Automation & Multimodal Screen Vision (Permission-Gated)<br>"
            "• M5 Autonomous Task Planner, Orchestrator & Verification Loop<br>"
            "• M6 Persistent SQLite FTS5 Long-Term, Episodic & Procedural Memory<br>"
            "• M7 Consented Self-Learning Workflow Engine with Versioning & Rollback<br>"
            "• M8 Futuristic PySide6 Desktop Interface, System Tray & Floating Mini Assistant<br>"
            "• M9 Self-Correction, Root-Cause Analysis, Checkpoints & System Health Monitoring<br><br>"
            "<b>Security & Privacy Guarantee:</b><br>"
            "Secrets are never logged, bundled, or stored in persistent memory. Explicit human approval "
            "is enforced before screen capture, messaging, form submission, deletion, or destructive operations."
        )
        info.setWordWrap(True)
        c_lay.addWidget(info)
        lay.addWidget(card)
        lay.addStretch(1)
