"""M8 Main Desktop Application Window combining sidebar navigation, tray, mini assistant, and global hotkeys."""

from __future__ import annotations

from pathlib import Path
import ctypes
import sys

from PySide6.QtCore import QAbstractNativeEventFilter, QEvent, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QIcon, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from aurix.ui.backend_bridge import AurixBackendHost
from aurix.ui.mini_assistant import MiniAssistantWindow
from aurix.ui.pages import (
    AboutPage,
    ActivityHistoryPage,
    ConversationPage,
    DashboardPage,
    MemoryManagerPage,
    PermissionsPage,
    SettingsPage,
    SystemHealthPage,
    TasksPage,
    WorkflowManagerPage,
)
from aurix.ui.settings_store import UiSettings, save_ui_settings
from aurix.ui.shortcuts import WM_HOTKEY, Win32GlobalHotkeyBridge
from aurix.ui.theme import build_stylesheet
from aurix.ui.tray import AurixTrayController


class _UiEventRelay(QObject):
    """Marshals background AurixBackendHost events safely onto the Qt GUI thread."""

    event_received = Signal(str, str, dict)


class _Win32HotkeyEventFilter(QAbstractNativeEventFilter):
    """Intercepts Windows WM_HOTKEY messages on the Qt native event loop."""

    def __init__(self, bridge: Win32GlobalHotkeyBridge) -> None:
        super().__init__()
        self.bridge = bridge

    def nativeEventFilter(self, eventType, message):  # type: ignore[override]
        if eventType in (b"windows_generic_MSG", "windows_generic_MSG"):
            try:
                class _MSG(ctypes.Structure):
                    _fields_ = [
                        ("hwnd", ctypes.c_void_p),
                        ("message", ctypes.c_uint),
                        ("wParam", ctypes.c_size_t),
                        ("lParam", ctypes.c_ssize_t),
                        ("time", ctypes.c_uint),
                        ("pt_x", ctypes.c_long),
                        ("pt_y", ctypes.c_long),
                    ]

                msg = _MSG.from_address(int(message))
                if msg.message == WM_HOTKEY:
                    if self.bridge.handle_native_wm_hotkey(int(msg.wParam)):
                        return True, 0
            except Exception:
                pass
        return False, 0


class _LegacyMemoryWorkflowFacade:
    """Backward-compatible facade mapping M8 tests to M10's split Memory & Workflow pages."""

    def __init__(self, memory_page: MemoryManagerPage, workflow_page: WorkflowManagerPage) -> None:
        self._mem = memory_page
        self._wf = workflow_page

    @property
    def mem_table(self):
        return self._mem.mem_table

    @property
    def wf_table(self):
        return self._wf.wf_table

    def refresh_memory_view(self) -> None:
        self._mem.refresh_memory_view()

    def refresh_workflow_view(self, snap: dict) -> None:
        self._wf.refresh_workflow_view(snap)


class AurixMainWindow(QMainWindow):
    """Primary futuristic dark AURIX 1.0 desktop window with tray, mini assistant, and 10 workspaces."""

    def __init__(self, backend: AurixBackendHost) -> None:
        super().__init__()
        self.backend = backend
        self._allow_close_exit = False
        self._nav_buttons: list[QPushButton] = []

        self.setWindowTitle("AURIX AI 1.0 — Advanced Unified Reasoning & Intelligent eXecution")
        icon_path = Path(__file__).resolve().parent / "assets" / "AURIX.ico"
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))
        self.setMinimumSize(1120, 740)
        self.resize(1280, 820)

        root = QWidget()
        root.setObjectName("AurixRoot")
        self.setCentralWidget(root)
        outer_layout = QHBoxLayout(root)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        # Sidebar
        sidebar = QFrame()
        sidebar.setObjectName("NavSidebar")
        sidebar.setFixedWidth(226)
        side_lay = QVBoxLayout(sidebar)
        side_lay.setContentsMargins(14, 18, 14, 16)
        side_lay.setSpacing(8)

        brand = QLabel("A U R I X")
        brand.setStyleSheet("font-size: 21px; font-weight: 800; color: #00F0FF; letter-spacing: 3px;")
        tagline = QLabel("Voice-First Autonomous Agent")
        tagline.setObjectName("MutedLabel")
        side_lay.addWidget(brand)
        side_lay.addWidget(tagline)
        side_lay.addSpacing(10)

        self.stack = QStackedWidget()
        self.page_dashboard = DashboardPage()
        self.page_conversation = ConversationPage()
        self.page_tasks = TasksPage()
        self.page_memory = MemoryManagerPage(backend)
        self.page_workflows = WorkflowManagerPage(backend)
        self.page_memory_wf = _LegacyMemoryWorkflowFacade(self.page_memory, self.page_workflows)
        self.page_permissions = PermissionsPage()
        self.page_health = SystemHealthPage(backend)
        self.page_history = ActivityHistoryPage(backend)
        self.page_settings = SettingsPage(backend)
        self.page_about = AboutPage(backend)

        pages = [
            ("Dashboard", self.page_dashboard),
            ("AI Assistant", self.page_conversation),
            ("Task Manager", self.page_tasks),
            ("Memory Manager", self.page_memory),
            ("Workflow Manager", self.page_workflows),
            ("Permission Center", self.page_permissions),
            ("System Health", self.page_health),
            ("Activity History", self.page_history),
            ("Settings", self.page_settings),
            ("About AURIX", self.page_about),
        ]
        for idx, (label, widget) in enumerate(pages):
            self.stack.addWidget(widget)
            btn = QPushButton(label)
            btn.setObjectName("NavBtn")
            btn.setProperty("active", idx == 0)
            btn.clicked.connect(lambda _=False, i=idx: self.switch_page(i))
            self._nav_buttons.append(btn)
            side_lay.addWidget(btn)

        side_lay.addStretch(1)
        self.btn_mini = QPushButton("Floating Mini Assistant")
        self.btn_mini.clicked.connect(self.toggle_mini_assistant)
        self.btn_side_stop = QPushButton("Emergency Stop")
        self.btn_side_stop.setObjectName("DangerBtn")
        self.btn_side_stop.clicked.connect(self._on_emergency_stop)
        side_lay.addWidget(self.btn_mini)
        side_lay.addWidget(self.btn_side_stop)
        outer_layout.addWidget(sidebar)

        # Right area: top privacy strip + stacked pages
        right_col = QVBoxLayout()
        right_col.setContentsMargins(0, 0, 0, 0)
        right_col.setSpacing(0)

        privacy_strip = QFrame()
        privacy_strip.setStyleSheet("background-color: #080D18; border-bottom: 1px solid #1E2B45;")
        ps_lay = QHBoxLayout(privacy_strip)
        ps_lay.setContentsMargins(16, 6, 16, 6)
        ps_lay.setSpacing(14)

        self.ind_mode = QLabel("MODE: STANDBY / OFFLINE")
        self.ind_mic = QLabel("MIC: STANDBY")
        self.ind_screen = QLabel("SCREEN: OFF")
        self.ind_obs = QLabel("WORKFLOW OBS: OFF")
        self.ind_approvals = QPushButton("Approvals: 0")
        self.ind_approvals.setFlat(True)
        self.ind_approvals.clicked.connect(lambda: self.switch_page(5))

        for lbl in (self.ind_mode, self.ind_mic, self.ind_screen, self.ind_obs):
            lbl.setStyleSheet("font-size: 11px; font-weight: 700; color: #8FA3C7;")
            ps_lay.addWidget(lbl)
        ps_lay.addStretch(1)
        ps_lay.addWidget(self.ind_approvals)
        right_col.addWidget(privacy_strip)
        right_col.addWidget(self.stack, stretch=1)
        outer_layout.addLayout(right_col, stretch=1)

        # Floating Mini Assistant & Tray
        self.mini_window = MiniAssistantWindow(always_on_top=backend.settings.mini_always_on_top)
        if backend.settings.mini_x >= 0 and backend.settings.mini_y >= 0:
            self.mini_window.move(backend.settings.mini_x, backend.settings.mini_y)

        self.tray = AurixTrayController(self)
        self.tray.show()

        # Wire Signals
        self._connect_signals()

        # Backend event relay + telemetry refresh timer
        self._relay = _UiEventRelay(self)
        self._relay.event_received.connect(self._on_backend_ui_event)
        self.backend.bus.subscribe(lambda evt: self._relay.event_received.emit(evt.kind, evt.message, evt.payload))

        self._refresh_timer = QTimer(self)
        self._refresh_timer.setInterval(300)
        self._refresh_timer.timeout.connect(self.refresh_all)
        self._refresh_timer.start()

        # Global Shortcuts + in-window fallback QShortcuts
        self.hotkey_bridge = Win32GlobalHotkeyBridge()
        self._native_filter = _Win32HotkeyEventFilter(self.hotkey_bridge)
        app = QApplication.instance()
        if app is not None:
            app.installNativeEventFilter(self._native_filter)
        self._qt_shortcuts: list[QShortcut] = []
        self._apply_settings_visuals(backend.settings)
        self.refresh_all()

    def _connect_signals(self) -> None:
        self.page_dashboard.activate_clicked.connect(self._on_activate)
        self.page_dashboard.mic_toggle_clicked.connect(self._on_toggle_mic)
        self.page_dashboard.stop_clicked.connect(self._on_emergency_stop)

        self.page_conversation.send_text_requested.connect(self.backend.send_user_message)
        self.page_conversation.mic_toggle_requested.connect(self._on_toggle_mic)
        self.page_conversation.voice_output_toggled.connect(self._on_voice_output_toggle)
        self.page_conversation.stop_generation_requested.connect(self._on_emergency_stop)
        self.page_conversation.new_conversation_requested.connect(self.backend.new_conversation)
        self.page_conversation.clear_conversation_requested.connect(self.backend.new_conversation)
        self.page_conversation.activate_requested.connect(self._on_activate)

        self.page_tasks.pause_requested.connect(lambda: self.backend.orchestrator.pause_task("Paused from Tasks UI."))
        self.page_tasks.resume_requested.connect(lambda: self.backend.submit_coro(self.backend.orchestrator.continue_task()))
        self.page_tasks.retry_requested.connect(lambda: self.backend.submit_coro(self.backend.orchestrator.try_another_way()))
        self.page_tasks.cancel_requested.connect(lambda: self.backend.orchestrator.cancel_task())

        self.page_memory.memory_toggled.connect(self._on_memory_toggle)
        self.page_memory.private_session_toggled.connect(self._on_private_toggle)
        self.page_memory.retention_changed.connect(self._on_retention_change)
        self.page_workflows.run_workflow_requested.connect(self._on_run_workflow)

        self.page_permissions.decision_made.connect(self._on_permission_decision)
        self.page_settings.settings_saved.connect(self._apply_settings_visuals)

        self.mini_window.activate_requested.connect(self._on_activate)
        self.mini_window.mic_toggled.connect(self._on_toggle_mic)
        self.mini_window.stop_requested.connect(self._on_emergency_stop)
        self.mini_window.expand_requested.connect(self.restore_from_tray)
        self.mini_window.position_changed.connect(self._on_mini_moved)

        self.tray.restore_requested.connect(self.restore_from_tray)
        self.tray.start_conversation_requested.connect(self._on_activate)
        self.tray.toggle_mic_requested.connect(self._on_toggle_mic)
        self.tray.stop_task_requested.connect(self._on_emergency_stop)
        self.tray.toggle_mini_requested.connect(self.toggle_mini_assistant)
        self.tray.exit_requested.connect(self.exit_application)

    def switch_page(self, index: int) -> None:
        self.stack.setCurrentIndex(index)
        for i, btn in enumerate(self._nav_buttons):
            btn.setProperty("active", i == index)
            btn.style().unpolish(btn)
            btn.style().polish(btn)
        if index == 3:
            self.page_memory.refresh_memory_view()
        elif index == 4:
            self.page_workflows.refresh_workflow_view(self.backend.build_dashboard_snapshot())
        elif index == 6:
            self.page_health.refresh_health(self.backend.build_dashboard_snapshot())
        elif index == 7:
            self.page_history.refresh_history(self.backend.build_dashboard_snapshot())

    def _apply_settings_visuals(self, settings: UiSettings) -> None:
        app = QApplication.instance()
        if app is not None:
            app.setStyleSheet(build_stylesheet(settings.theme))
        self.page_dashboard.core_orb.set_reduced_motion(settings.reduced_motion, settings.animation_quality)
        self.mini_window.orb.set_reduced_motion(settings.reduced_motion, settings.animation_quality)
        self.register_shortcuts(settings)

    def register_shortcuts(self, settings: UiSettings) -> None:
        for sc in self._qt_shortcuts:
            sc.setEnabled(False)
            sc.deleteLater()
        self._qt_shortcuts.clear()

        mappings = [
            (settings.shortcut_activate, self._on_activate),
            (settings.shortcut_toggle_mic, self._on_toggle_mic),
            (settings.shortcut_emergency_stop, self._on_emergency_stop),
        ]
        for seq_str, slot in mappings:
            sc = QShortcut(QKeySequence(seq_str), self)
            sc.setContext(Qt.ShortcutContext.ApplicationShortcut)
            sc.activated.connect(slot)
            self._qt_shortcuts.append(sc)

        warnings = self.hotkey_bridge.register_all(
            int(self.winId()),
            {
                "Activate AURIX": (settings.shortcut_activate, self._on_activate),
                "Toggle Microphone": (settings.shortcut_toggle_mic, self._on_toggle_mic),
                "Emergency Stop": (settings.shortcut_emergency_stop, self._on_emergency_stop),
            },
        )
        if warnings and self.isVisible():
            QMessageBox.warning(self, "Global Shortcut Warning", "\n".join(warnings))

    # ------------------------------------------------------------------
    # Actions & Event Handlers
    # ------------------------------------------------------------------

    def _on_activate(self) -> None:
        self.backend.activate_aurix(source="desktop_ui")
        self.refresh_all()

    def _on_toggle_mic(self) -> None:
        self.backend.toggle_mic()
        self.refresh_all()

    def _on_emergency_stop(self) -> None:
        self.backend.emergency_stop()
        self.refresh_all()

    def _on_voice_output_toggle(self, enabled: bool) -> None:
        self.backend.settings.voice_response_enabled = bool(enabled)
        if not enabled and self.backend.audio is not None:
            self.backend.audio.clear_playback()
        save_ui_settings(self.backend.settings_path, self.backend.settings)

    def _on_memory_toggle(self, enabled: bool) -> None:
        self.backend.settings.memory_enabled = bool(enabled)
        self.backend.config.memory_enabled = bool(enabled)
        save_ui_settings(self.backend.settings_path, self.backend.settings)
        self.refresh_all()

    def _on_private_toggle(self, private: bool) -> None:
        self.backend.settings.private_session = bool(private)
        self.backend.config.memory_enabled = bool(self.backend.settings.memory_enabled and not private)
        if self.backend.live is not None:
            self.backend.live.memory_manager = None if private else self.backend.memory_manager
        save_ui_settings(self.backend.settings_path, self.backend.settings)
        self.refresh_all()

    def _on_retention_change(self, days: int) -> None:
        self.backend.settings.memory_retention_days = int(days)
        save_ui_settings(self.backend.settings_path, self.backend.settings)

    def _on_run_workflow(self, wf_id: str, inputs_json: str) -> None:
        async def _run() -> None:
            res = await self.backend.workflow_controller.run_workflow(
                wf_id,
                inputs_json=inputs_json,
                approved=False,
                action_id=f"ui-wf-{wf_id}",
            )
            self.backend.latest_reply = res.message
            self.backend.bus.emit("snapshot", "")

        self.backend.submit_coro(_run())
        self.switch_page(2)

    def _on_permission_decision(self, request_id: str, decision: str) -> None:
        self.backend.resolve_approval(request_id, decision)
        self.refresh_all()

    def _on_mini_moved(self, x: int, y: int) -> None:
        self.backend.settings.mini_x = x
        self.backend.settings.mini_y = y
        save_ui_settings(self.backend.settings_path, self.backend.settings)

    def _on_backend_ui_event(self, kind: str, _msg: str, payload: dict) -> None:
        if kind == "amplitude":
            amp = float(payload.get("amplitude", 0.0))
            snap = self.backend.build_dashboard_snapshot()
            self.page_dashboard.core_orb.set_backend_state(snap["core_state"], amp)
            if self.mini_window.isVisible():
                self.mini_window.orb.set_backend_state(snap["core_state"], amp)
            return
        if kind == "approval_requested" and self.backend.settings.notifications_enabled:
            self.tray.showMessage("AURIX Approval Required", _msg[:140])
            self.switch_page(5)
        self.refresh_all()

    def refresh_all(self) -> None:
        snap = self.backend.build_dashboard_snapshot()
        self.page_dashboard.update_snapshot(snap, reduced_motion=self.backend.settings.reduced_motion)
        self.page_conversation.refresh_messages(list(self.backend.messages), snap)
        self.page_tasks.update_plan(snap.get("active_plan"))
        self.page_permissions.refresh_approvals(self.backend.pending_approvals)
        cur = self.stack.currentIndex()
        if cur == 3:
            self.page_memory.refresh_memory_view()
        elif cur == 4:
            self.page_workflows.refresh_workflow_view(snap)
        elif cur == 6:
            self.page_health.refresh_health(snap)
        elif cur == 7:
            self.page_history.refresh_history(snap)
        if self.mini_window.isVisible():
            self.mini_window.update_snapshot(snap)

        mode_txt = str(snap.get("operating_mode", "OFFLINE (Local Only)")).upper()
        self.ind_mode.setText(f"MODE: {mode_txt}")
        self.ind_mode.setStyleSheet(
            "font-size: 11px; font-weight: 700; color: #10B981;"
            if snap.get("connected") and not snap.get("offline_mode")
            else "font-size: 11px; font-weight: 700; color: #F59E0B;"
        )
        self.ind_mic.setText(f"MIC: {str(snap['mic_status']).upper()}")
        if snap.get("screen_capture_active"):
            self.ind_screen.setText("SCREEN: ACTIVE")
            self.ind_screen.setStyleSheet("font-size: 11px; font-weight: 700; color: #F59E0B;")
        else:
            self.ind_screen.setText("SCREEN: OFF")
            self.ind_screen.setStyleSheet("font-size: 11px; font-weight: 700; color: #8FA3C7;")

        if snap.get("workflow_observing"):
            self.ind_obs.setText("WORKFLOW OBS: ACTIVE")
            self.ind_obs.setStyleSheet("font-size: 11px; font-weight: 700; color: #EF4444;")
        else:
            self.ind_obs.setText("WORKFLOW OBS: OFF")
            self.ind_obs.setStyleSheet("font-size: 11px; font-weight: 700; color: #8FA3C7;")

        p_cnt = int(snap.get("pending_approval_count", 0))
        self.ind_approvals.setText(f"Approvals: {p_cnt}")
        self.ind_approvals.setStyleSheet(
            "color: #F59E0B; font-weight: 700;" if p_cnt else "color: #8FA3C7;"
        )
        self.tray.update_status(snap["core_state"].value, str(snap["mic_status"]))

    # ------------------------------------------------------------------
    # Tray, Minimize & Shutdown Lifecycle
    # ------------------------------------------------------------------

    def toggle_mini_assistant(self) -> None:
        if self.mini_window.isVisible():
            self.mini_window.hide()
            self.mini_window.orb.set_minimized(True)
        else:
            self.mini_window.orb.set_minimized(False)
            self.mini_window.update_snapshot(self.backend.build_dashboard_snapshot())
            self.mini_window.show()
            self.mini_window.raise_()

    def restore_from_tray(self) -> None:
        self.page_dashboard.core_orb.set_minimized(False)
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def changeEvent(self, event: QEvent) -> None:  # type: ignore[override]
        if event.type() == QEvent.Type.WindowStateChange:
            minimized = bool(self.windowState() & Qt.WindowState.WindowMinimized)
            self.page_dashboard.core_orb.set_minimized(minimized or not self.isVisible())
            if minimized and self.backend.settings.minimize_to_tray and self.tray.isSystemTrayAvailable():
                QTimer.singleShot(0, self.hide)
        super().changeEvent(event)

    def closeEvent(self, event: QCloseEvent) -> None:  # type: ignore[override]
        if not self._allow_close_exit and self.backend.settings.minimize_to_tray and self.tray.isSystemTrayAvailable():
            event.ignore()
            self.page_dashboard.core_orb.set_minimized(True)
            self.hide()
            if self.backend.settings.notifications_enabled:
                self.tray.showMessage("AURIX Running in Background", "AURIX minimized to tray. Say 'Hey Aurix' or Ctrl+Alt+A.")
            return
        self._cleanup_before_exit()
        event.accept()

    def _cleanup_before_exit(self) -> None:
        self._refresh_timer.stop()
        self.page_dashboard.core_orb.set_minimized(True)
        self.mini_window.orb.set_minimized(True)
        self.hotkey_bridge.unregister_all()
        self.mini_window.close()
        self.tray.hide()
        self.backend.shutdown()

    def exit_application(self) -> None:
        self._allow_close_exit = True
        self.close()
        app = QApplication.instance()
        if app is not None:
            app.quit()
