"""M8.6 Settings Page configuring voice, wake word, privacy, shortcuts, theme & explicit startup."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import Qt

from aurix.audio import list_audio_devices
from aurix.ui.settings_store import UiSettings, mask_secret, set_windows_startup


class SettingsPage(QWidget):
    """Comprehensive, secret-safe AURIX settings form persisted to workspace JSON."""

    settings_saved = Signal(object)  # emits UiSettings

    def __init__(self, backend, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.backend = backend

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        hdr = QHBoxLayout()
        title = QLabel("Settings & Privacy Controls")
        title.setObjectName("PageTitle")
        self.btn_save = QPushButton("Save && Apply Settings")
        self.btn_save.setObjectName("PrimaryBtn")
        self.btn_save.clicked.connect(self._on_save)
        hdr.addWidget(title)
        hdr.addStretch(1)
        hdr.addWidget(self.btn_save)
        root.addLayout(hdr)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        card = QFrame()
        card.setObjectName("GlassCard")
        form = QFormLayout(card)
        form.setContentsMargins(16, 16, 16, 16)
        form.setSpacing(10)

        # Model, Voice, Audio Devices
        self.ed_model = QLineEdit(backend.settings.gemini_model)
        self.cmb_voice = QComboBox()
        self.cmb_voice.addItems(["Puck", "Charon", "Kore", "Fenrir", "Aoede"])
        self.cmb_voice.setCurrentText(backend.settings.voice_name)
        self.chk_voice_resp = QCheckBox("Enable spoken voice responses")
        self.chk_voice_resp.setChecked(backend.settings.voice_response_enabled)

        self.cmb_in_dev = QComboBox()
        self.cmb_out_dev = QComboBox()
        self._populate_audio_devices()

        # Wake word & sensitivity
        self.chk_wake = QCheckBox("Enable local 'Hey Aurix' wake-word standby (zero cloud audio in standby)")
        self.chk_wake.setChecked(backend.settings.wake_word_enabled)
        self.sld_sens = QSlider(Qt.Orientation.Horizontal)
        self.sld_sens.setRange(10, 100)
        self.sld_sens.setValue(int(round(backend.settings.wake_word_sensitivity * 100)))
        self.chk_chime = QCheckBox("Play subtle activation sound on wake")
        self.chk_chime.setChecked(backend.settings.activation_sound_enabled)
        self.spn_inactivity = QDoubleSpinBox()
        self.spn_inactivity.setRange(5.0, 300.0)
        self.spn_inactivity.setValue(backend.settings.inactivity_timeout_seconds)

        # Browser, Language, Screen, Memory, Workflow
        self.cmb_browser = QComboBox()
        self.cmb_browser.addItems(["auto", "chrome", "edge", "brave", "chromium"])
        self.cmb_browser.setCurrentText(backend.settings.preferred_browser)
        self.cmb_lang = QComboBox()
        self.cmb_lang.addItems(["Auto (English / Hindi / Hinglish)", "English", "Hindi"])
        self.cmb_lang.setCurrentText(backend.settings.conversation_language)
        self.chk_screen = QCheckBox("Allow on-demand screen access (always prompts before capture)")
        self.chk_screen.setChecked(backend.settings.screen_access_enabled)
        self.chk_mem = QCheckBox("Enable persistent M6 local memory")
        self.chk_mem.setChecked(backend.settings.memory_enabled)
        self.spn_ret = QSpinBox()
        self.spn_ret.setRange(1, 3650)
        self.spn_ret.setValue(backend.settings.memory_retention_days)
        self.chk_wf = QCheckBox("Allow consented M7 workflow observation")
        self.chk_wf.setChecked(backend.settings.workflow_observation_enabled)

        # System, Tray, Theme, Animation
        self.chk_startup = QCheckBox("Launch AURIX at Windows sign-in (explicit opt-in only)")
        self.chk_startup.setChecked(backend.settings.startup_enabled)
        self.chk_offline = QCheckBox("Offline Mode (local apps, files, memory & health only; pause cloud AI)")
        self.chk_offline.setChecked(backend.settings.offline_mode)
        self.chk_notif = QCheckBox("Enable desktop notifications")
        self.chk_notif.setChecked(backend.settings.notifications_enabled)
        self.chk_tray = QCheckBox("Minimize to Windows system tray on close")
        self.chk_tray.setChecked(backend.settings.minimize_to_tray)
        self.cmb_theme = QComboBox()
        self.cmb_theme.addItems(["obsidian_cyan", "midnight_violet"])
        self.cmb_theme.setCurrentText(backend.settings.theme)
        self.cmb_anim = QComboBox()
        self.cmb_anim.addItems(["high", "balanced", "reduced"])
        self.cmb_anim.setCurrentText(backend.settings.animation_quality)
        self.chk_reduced = QCheckBox("Reduced motion mode (low GPU)")
        self.chk_reduced.setChecked(backend.settings.reduced_motion)

        # Shortcuts & Secret Masking
        self.ed_sc_act = QLineEdit(backend.settings.shortcut_activate)
        self.ed_sc_mic = QLineEdit(backend.settings.shortcut_toggle_mic)
        self.ed_sc_stop = QLineEdit(backend.settings.shortcut_emergency_stop)
        self.lbl_api_masked = QLabel(mask_secret(backend.config.api_key))
        self.lbl_api_masked.setObjectName("MutedLabel")

        form.addRow("Gemini Model:", self.ed_model)
        form.addRow("Voice:", self.cmb_voice)
        form.addRow("Voice Output:", self.chk_voice_resp)
        form.addRow("Input Microphone:", self.cmb_in_dev)
        form.addRow("Output Speaker:", self.cmb_out_dev)
        form.addRow("Wake Word:", self.chk_wake)
        form.addRow("Wake Sensitivity (%):", self.sld_sens)
        form.addRow("Activation Sound:", self.chk_chime)
        form.addRow("Standby Timeout (s):", self.spn_inactivity)
        form.addRow("Preferred Browser:", self.cmb_browser)
        form.addRow("Language:", self.cmb_lang)
        form.addRow("Screen Access:", self.chk_screen)
        form.addRow("Persistent Memory:", self.chk_mem)
        form.addRow("Retention Days:", self.spn_ret)
        form.addRow("Workflow Observation:", self.chk_wf)
        form.addRow("Operating Mode:", self.chk_offline)
        form.addRow("Windows Startup:", self.chk_startup)
        form.addRow("Notifications:", self.chk_notif)
        form.addRow("Tray Behavior:", self.chk_tray)
        form.addRow("Theme:", self.cmb_theme)
        form.addRow("Animation Quality:", self.cmb_anim)
        form.addRow("Accessibility:", self.chk_reduced)
        form.addRow("Shortcut Activate:", self.ed_sc_act)
        form.addRow("Shortcut Toggle Mic:", self.ed_sc_mic)
        form.addRow("Shortcut Emergency Stop:", self.ed_sc_stop)
        form.addRow("Gemini API Key (Protected):", self.lbl_api_masked)

        scroll.setWidget(card)
        root.addWidget(scroll, stretch=1)

    def _populate_audio_devices(self) -> None:
        self.cmb_in_dev.addItem("")
        self.cmb_out_dev.addItem("")
        try:
            for dev in list_audio_devices():
                if dev.max_input_channels > 0:
                    self.cmb_in_dev.addItem(dev.name)
                if dev.max_output_channels > 0:
                    self.cmb_out_dev.addItem(dev.name)
        except Exception:
            pass
        self.cmb_in_dev.setCurrentText(self.backend.settings.input_device)
        self.cmb_out_dev.setCurrentText(self.backend.settings.output_device)

    def _on_save(self) -> None:
        prev_startup = self.backend.settings.startup_enabled
        s = UiSettings(
            gemini_model=self.ed_model.text().strip() or "gemini-4-live",
            voice_name=self.cmb_voice.currentText(),
            voice_response_enabled=self.chk_voice_resp.isChecked(),
            input_device=self.cmb_in_dev.currentText(),
            output_device=self.cmb_out_dev.currentText(),
            wake_word_enabled=self.chk_wake.isChecked(),
            wake_word_phrase=self.backend.settings.wake_word_phrase,
            wake_word_sensitivity=self.sld_sens.value() / 100.0,
            activation_sound_enabled=self.chk_chime.isChecked(),
            inactivity_timeout_seconds=float(self.spn_inactivity.value()),
            preferred_browser=self.cmb_browser.currentText(),
            conversation_language=self.cmb_lang.currentText(),
            screen_access_enabled=self.chk_screen.isChecked(),
            memory_enabled=self.chk_mem.isChecked(),
            memory_retention_days=int(self.spn_ret.value()),
            private_session=self.backend.settings.private_session,
            workflow_observation_enabled=self.chk_wf.isChecked(),
            startup_enabled=self.chk_startup.isChecked(),
            notifications_enabled=self.chk_notif.isChecked(),
            theme=self.cmb_theme.currentText(),
            animation_quality=self.cmb_anim.currentText(),
            reduced_motion=self.chk_reduced.isChecked(),
            shortcut_activate=self.ed_sc_act.text().strip(),
            shortcut_toggle_mic=self.ed_sc_mic.text().strip(),
            shortcut_emergency_stop=self.ed_sc_stop.text().strip(),
            mini_always_on_top=self.backend.settings.mini_always_on_top,
            mini_x=self.backend.settings.mini_x,
            mini_y=self.backend.settings.mini_y,
            minimize_to_tray=self.chk_tray.isChecked(),
            offline_mode=self.chk_offline.isChecked(),
            first_launch_completed=self.backend.settings.first_launch_completed,
        )
        errors = self.backend.update_and_save_settings(s)
        if errors:
            QMessageBox.warning(self, "Invalid Shortcut / Setting", "\n".join(errors))
            return

        if s.startup_enabled != prev_startup:
            set_windows_startup(s.startup_enabled)

        self.settings_saved.emit(s)
        QMessageBox.information(self, "Settings Saved", "Settings applied and persisted.")
