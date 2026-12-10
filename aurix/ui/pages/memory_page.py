"""Dedicated M10 Memory Manager Page for M6 long-term memory, preferences, and short-term summary."""

from __future__ import annotations

import json

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


class MemoryManagerPage(QWidget):
    """GUI manager for M6 persistent SQLite memory, preferences, and rolling session context."""

    memory_toggled = Signal(bool)
    private_session_toggled = Signal(bool)
    retention_changed = Signal(int)

    def __init__(self, backend, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.backend = backend

        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(10)

        title = QLabel("Memory Manager (M6)")
        title.setObjectName("PageTitle")
        sub = QLabel("Search, update, or remove authorized persistent memories, preferences, and summaries.")
        sub.setObjectName("MutedLabel")
        lay.addWidget(title)
        lay.addWidget(sub)

        top_bar = QHBoxLayout()
        self.mem_search = QLineEdit()
        self.mem_search.setPlaceholderText("Search memories, projects, or episodes...")
        self.btn_mem_search = QPushButton("Search")
        self.btn_mem_edit = QPushButton("Edit Selected")
        self.btn_mem_del = QPushButton("Delete Selected")
        self.btn_mem_del.setObjectName("DangerBtn")
        self.btn_mem_prefs = QPushButton("View Preferences")

        self.btn_mem_search.clicked.connect(self.refresh_memory_view)
        self.mem_search.returnPressed.connect(self.refresh_memory_view)
        self.btn_mem_edit.clicked.connect(self._edit_selected_memory)
        self.btn_mem_del.clicked.connect(self._delete_selected_memory)
        self.btn_mem_prefs.clicked.connect(self._show_preferences)

        for w in (
            self.mem_search,
            self.btn_mem_search,
            self.btn_mem_edit,
            self.btn_mem_del,
            self.btn_mem_prefs,
        ):
            top_bar.addWidget(w)
        lay.addLayout(top_bar)

        priv_row = QHBoxLayout()
        self.chk_mem_enabled = QCheckBox("Enable Persistent Memory")
        self.chk_mem_enabled.setChecked(self.backend.settings.memory_enabled)
        self.chk_private = QCheckBox("Private Session (No Persistence)")
        self.chk_private.setChecked(self.backend.settings.private_session)
        self.cmb_retention = QComboBox()
        self.cmb_retention.addItems(["30 days", "90 days", "365 days (Long-Term)", "Permanent"])
        self.cmb_retention.setCurrentIndex(2)

        self.chk_mem_enabled.toggled.connect(self.memory_toggled.emit)
        self.chk_private.toggled.connect(self.private_session_toggled.emit)
        self.cmb_retention.currentIndexChanged.connect(self._emit_retention)

        priv_row.addWidget(self.chk_mem_enabled)
        priv_row.addWidget(self.chk_private)
        priv_row.addWidget(QLabel("Default Retention:"))
        priv_row.addWidget(self.cmb_retention)
        priv_row.addStretch(1)
        lay.addLayout(priv_row)

        self.mem_table = QTableWidget(0, 5)
        self.mem_table.setHorizontalHeaderLabels(
            ["Memory ID", "Category", "Content (Secrets Masked)", "Retention", "Updated"]
        )
        self.mem_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        lay.addWidget(self.mem_table, stretch=1)

        summary_hdr = QLabel("Active Conversation Summary & Short-Term Context")
        summary_hdr.setObjectName("SectionHeading")
        self.txt_summary = QTextEdit()
        self.txt_summary.setReadOnly(True)
        self.txt_summary.setMaximumHeight(95)
        lay.addWidget(summary_hdr)
        lay.addWidget(self.txt_summary)

    def _emit_retention(self, idx: int) -> None:
        days = {0: 30, 1: 90, 2: 365, 3: 3650}.get(idx, 365)
        self.retention_changed.emit(days)

    def refresh_memory_view(self) -> None:
        mem = self.backend.memory_manager
        if mem is None:
            self.mem_table.setRowCount(0)
            return
        query = self.mem_search.text().strip()
        if query:
            hits = mem.recall(query, limit=20, include_episodes=False, include_procedures=False)
            records = [h.record for h in hits if hasattr(h.record, "memory_id")]
        else:
            records = mem.list_memories(limit=50)

        self.mem_table.setRowCount(len(records))
        for r, rec in enumerate(records):
            self.mem_table.setItem(r, 0, QTableWidgetItem(rec.memory_id))
            self.mem_table.setItem(r, 1, QTableWidgetItem(rec.category))
            self.mem_table.setItem(r, 2, QTableWidgetItem(rec.content))
            self.mem_table.setItem(r, 3, QTableWidgetItem(rec.retention_policy))
            self.mem_table.setItem(r, 4, QTableWidgetItem(rec.updated_at[:19]))

        self.txt_summary.setPlainText(
            self.backend.orchestrator.context.summarize_turns()
            or "No rolling session summary recorded yet."
        )

    def _selected_memory_id(self) -> str:
        row = self.mem_table.currentRow()
        if row < 0:
            return ""
        item = self.mem_table.item(row, 0)
        return item.text().strip() if item else ""

    def _edit_selected_memory(self) -> None:
        mem_id = self._selected_memory_id()
        if not mem_id or self.backend.memory_manager is None:
            QMessageBox.information(self, "Edit Memory", "Select a memory row first.")
            return
        cur_item = self.mem_table.item(self.mem_table.currentRow(), 2)
        new_text, ok = QInputDialog.getText(
            self,
            "Update Authorized Memory",
            f"Edit memory {mem_id}:",
            text=(cur_item.text() if cur_item else ""),
        )
        if not ok or not new_text.strip():
            return
        res = self.backend.memory_manager.update_memory(mem_id, new_text.strip())
        if not res.get("ok"):
            QMessageBox.warning(self, "Memory Policy", str(res.get("message")))
        self.refresh_memory_view()

    def _delete_selected_memory(self) -> None:
        mem_id = self._selected_memory_id()
        if not mem_id or self.backend.memory_manager is None:
            QMessageBox.information(self, "Delete Memory", "Select a memory row first.")
            return
        self.backend.memory_manager.forget(memory_id=mem_id)
        self.refresh_memory_view()

    def _show_preferences(self) -> None:
        if self.backend.memory_manager is None:
            return
        prefs = self.backend.memory_manager.get_user_preferences()
        QMessageBox.information(self, "Saved User Preferences", json.dumps(prefs, indent=2))
