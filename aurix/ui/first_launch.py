"""M10 First-Launch Configuration Wizard for secure Gemini API key, audio, and mode setup."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from aurix.audio import list_audio_devices
from aurix.config import resolve_default_env_path
from aurix.ui.settings_store import mask_secret, save_env_api_key, save_ui_settings


class FirstLaunchWizard(QDialog):
    """Guides first-time desktop users through secure local .env setup without storing secrets in JSON."""

    def __init__(
        self,
        backend,
        *,
        env_path: Path | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.backend = backend
        self.env_path = env_path or resolve_default_env_path()
        self.setWindowTitle("AURIX 1.0 — First-Launch Setup")
        self.setMinimumWidth(520)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 18, 18, 18)
        lay.setSpacing(12)

        hdr = QLabel("Welcome to AURIX AI 1.0")
        hdr.setObjectName("PageTitle")
        desc = QLabel(
            "Configure your Gemini API key locally (.env), choose your audio devices, "
            "or start in Offline Mode (local apps, files, memory & health only). "
            "Your key is never stored in plain JSON settings or crash logs."
        )
        desc.setWordWrap(True)
        desc.setObjectName("MutedLabel")
        lay.addWidget(hdr)
        lay.addWidget(desc)

        form = QFormLayout()
        self.lbl_status = QLabel(mask_secret(backend.config.api_key))
        self.ed_api_key = QLineEdit()
        self.ed_api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.ed_api_key.setPlaceholderText("Paste GEMINI_API_KEY (saved only to local .env)")

        self.cmb_in = QComboBox()
        self.cmb_out = QComboBox()
        self.cmb_in.addItem("")
        self.cmb_out.addItem("")
        try:
            for d in list_audio_devices():
                if d.max_input_channels > 0:
                    self.cmb_in.addItem(d.name)
                if d.max_output_channels > 0:
                    self.cmb_out.addItem(d.name)
        except Exception:
            pass
        self.cmb_in.setCurrentText(backend.settings.input_device)
        self.cmb_out.setCurrentText(backend.settings.output_device)

        self.cmb_browser = QComboBox()
        self.cmb_browser.addItems(["auto", "chrome", "edge", "brave", "chromium"])
        self.cmb_browser.setCurrentText(backend.settings.preferred_browser)

        self.chk_offline = QCheckBox("Start in Offline Mode (local tools only; skip Gemini cloud connection)")
        self.chk_offline.setChecked(backend.settings.offline_mode)

        form.addRow("Current API Key:", self.lbl_status)
        form.addRow("Gemini API Key:", self.ed_api_key)
        form.addRow("Input Microphone:", self.cmb_in)
        form.addRow("Output Speaker:", self.cmb_out)
        form.addRow("Preferred Browser:", self.cmb_browser)
        form.addRow("Mode:", self.chk_offline)
        lay.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch(1)
        self.btn_skip = QPushButton("Skip for Now")
        self.btn_save = QPushButton("Save & Launch AURIX")
        self.btn_save.setObjectName("PrimaryBtn")
        self.btn_skip.clicked.connect(self._on_skip)
        self.btn_save.clicked.connect(self._on_save)
        btns.addWidget(self.btn_skip)
        btns.addWidget(self.btn_save)
        lay.addLayout(btns)

    def _on_skip(self) -> None:
        self.backend.settings.first_launch_completed = True
        save_ui_settings(self.backend.settings_path, self.backend.settings)
        self.reject()

    def _on_save(self) -> None:
        raw_key = self.ed_api_key.text().strip()
        offline = self.chk_offline.isChecked()
        if not raw_key and not offline and not self.backend.config.api_key:
            QMessageBox.information(
                self,
                "API Key or Offline Mode",
                "Enter your GEMINI_API_KEY for online voice AI, or select Offline Mode to use local capabilities.",
            )
            return

        if raw_key:
            save_env_api_key(self.env_path, raw_key)
            self.backend.config.api_key = raw_key
            self.ed_api_key.clear()

        s = self.backend.settings
        s.input_device = self.cmb_in.currentText()
        s.output_device = self.cmb_out.currentText()
        s.preferred_browser = self.cmb_browser.currentText()
        s.offline_mode = offline
        s.first_launch_completed = True
        self.backend.update_and_save_settings(s)
        self.accept()
