"""Application entry point launching the PySide6 AURIX M8 desktop interface."""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication

from aurix.config import AurixConfig
from aurix.ui.backend_bridge import AurixBackendHost
from aurix.ui.main_window import AurixMainWindow


def launch_desktop_app(
    *,
    config: AurixConfig | None = None,
    minimized: bool = False,
    auto_connect_live: bool = True,
) -> int:
    """Create Qt application, start AURIX async backend thread, and run event loop."""
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    backend = AurixBackendHost(config=config)
    backend.start(auto_connect_live=auto_connect_live)

    window = AurixMainWindow(backend)
    if minimized and window.tray.isSystemTrayAvailable():
        window.hide()
        window.page_dashboard.core_orb.set_minimized(True)
    else:
        window.show()

    rc = app.exec()
    backend.shutdown()
    return int(rc)
