"""Application entry point launching the PySide6 AURIX M8 desktop interface."""

from __future__ import annotations

import os
import sys

from PySide6.QtCore import Qt
from PySide6.QtGui import QGuiApplication, QIcon
from PySide6.QtWidgets import QApplication

from pathlib import Path

from aurix.config import AurixConfig, _PLACEHOLDER_KEYS
from aurix.diagnostics import install_crash_handler
from aurix.ui.backend_bridge import AurixBackendHost
from aurix.ui.first_launch import FirstLaunchWizard
from aurix.ui.main_window import AurixMainWindow


def launch_desktop_app(
    *,
    config: AurixConfig | None = None,
    minimized: bool = False,
    auto_connect_live: bool = True,
    show_first_launch_if_needed: bool = True,
) -> int:
    """Create Qt application, start AURIX async backend thread, and run event loop."""
    QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    icon_path = Path(__file__).resolve().parent / "assets" / "AURIX.ico"
    if icon_path.is_file():
        app.setWindowIcon(QIcon(str(icon_path)))

    cfg = config or AurixConfig.from_env()
    install_crash_handler(cfg.workspace_dir, secrets_to_redact=(cfg.api_key,) if cfg.api_key else ())

    backend = AurixBackendHost(config=cfg)
    if (
        show_first_launch_if_needed
        and not backend.settings.first_launch_completed
        and not backend.settings.offline_mode
        and cfg.api_key in _PLACEHOLDER_KEYS
    ):
        FirstLaunchWizard(backend).exec()

    backend.start(auto_connect_live=(auto_connect_live and not backend.settings.offline_mode))

    window = AurixMainWindow(backend)
    if minimized and window.tray.isSystemTrayAvailable():
        window.hide()
        window.page_dashboard.core_orb.set_minimized(True)
    else:
        window.show()

    rc = app.exec()
    backend.shutdown()
    return int(rc)
