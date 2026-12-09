"""M8.3 Real-time Voice & Text Conversation Interface integrated with Gemini Live & Orchestrator."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QVBoxLayout,
    QWidget,
)


class ConversationPage(QWidget):
    """Unified voice + text conversation stream with audio controls and clipboard copy."""

    send_text_requested = Signal(str)
    mic_toggle_requested = Signal()
    voice_output_toggled = Signal(bool)
    stop_generation_requested = Signal()
    new_conversation_requested = Signal()
    clear_conversation_requested = Signal()
    activate_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(10)

        hdr = QHBoxLayout()
        title = QLabel("Conversation & Voice Stream")
        title.setObjectName("PageTitle")
        self.status_badge = QLabel("Standby")
        self.status_badge.setObjectName("MutedLabel")
        hdr.addWidget(title)
        hdr.addStretch(1)
        hdr.addWidget(self.status_badge)
        root.addLayout(hdr)

        # Toolbar: Audio, PTT, New Chat, Copy, Clear, Stop
        bar = QHBoxLayout()
        self.btn_ptt = QPushButton("Activate / Talk")
        self.btn_ptt.setObjectName("PrimaryBtn")
        self.btn_mic = QPushButton("Mute Mic")
        self.chk_speaker = QCheckBox("Voice Output")
        self.chk_speaker.setChecked(True)
        self.btn_stop = QPushButton("Stop Generation")
        self.btn_stop.setObjectName("DangerBtn")
        self.btn_new = QPushButton("New Conversation")
        self.btn_copy = QPushButton("Copy Text")
        self.btn_clear = QPushButton("Clear")

        self.btn_ptt.clicked.connect(self.activate_requested.emit)
        self.btn_mic.clicked.connect(self.mic_toggle_requested.emit)
        self.chk_speaker.toggled.connect(self.voice_output_toggled.emit)
        self.btn_stop.clicked.connect(self.stop_generation_requested.emit)
        self.btn_new.clicked.connect(self.new_conversation_requested.emit)
        self.btn_copy.clicked.connect(self._copy_messages)
        self.btn_clear.clicked.connect(self.clear_conversation_requested.emit)

        for w in (
            self.btn_ptt,
            self.btn_mic,
            self.chk_speaker,
            self.btn_stop,
            self.btn_new,
            self.btn_copy,
            self.btn_clear,
        ):
            bar.addWidget(w)
        bar.addStretch(1)
        root.addLayout(bar)

        self.transcript_list = QListWidget()
        self.transcript_list.setWordWrap(True)
        self.transcript_list.setAlternatingRowColors(True)
        root.addWidget(self.transcript_list, stretch=1)

        input_row = QHBoxLayout()
        self.input_box = QLineEdit()
        self.input_box.setPlaceholderText("Type an instruction or message for AURIX (Enter to send)...")
        self.btn_send = QPushButton("Send")
        self.btn_send.setObjectName("PrimaryBtn")
        self.input_box.returnPressed.connect(self._emit_send)
        self.btn_send.clicked.connect(self._emit_send)
        input_row.addWidget(self.input_box, stretch=1)
        input_row.addWidget(self.btn_send)
        root.addLayout(input_row)

    def _emit_send(self) -> None:
        text = self.input_box.text().strip()
        if not text:
            return
        self.input_box.clear()
        self.send_text_requested.emit(text)

    def _copy_messages(self) -> None:
        selected = self.transcript_list.selectedItems()
        if selected:
            text = "\n".join(item.text() for item in selected)
        else:
            text = "\n".join(
                self.transcript_list.item(i).text() for i in range(self.transcript_list.count())
            )
        QApplication.clipboard().setText(text)
        self.status_badge.setText("Copied transcript to clipboard.")

    def refresh_messages(self, messages: list, snap: dict) -> None:
        self.transcript_list.clear()
        for msg in messages:
            role_tag = "You" if msg.role == "user" else "AURIX"
            self.transcript_list.addItem(f"[{msg.timestamp[11:19]}] {role_tag}: {msg.text}")
        if self.transcript_list.count() > 0:
            self.transcript_list.scrollToBottom()
        self.btn_mic.setText("Unmute Mic" if snap.get("muted") else "Mute Mic")
        self.status_badge.setText(f"{snap['core_state'].value} | {snap.get('mic_status', '')}")
