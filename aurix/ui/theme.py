"""Futuristic obsidian-midnight + electric cyan/violet QSS theme and palette tokens."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ThemePalette:
    bg_primary: str
    bg_surface: str
    bg_glass: str
    border_subtle: str
    accent_cyan: str
    accent_violet: str
    text_primary: str
    text_muted: str
    success: str
    warning: str
    danger: str


OBSIDIAN_CYAN = ThemePalette(
    bg_primary="#05070D",
    bg_surface="#0B101B",
    bg_glass="#111829",
    border_subtle="#1E2B45",
    accent_cyan="#00F0FF",
    accent_violet="#8B5CF6",
    text_primary="#E6F1FF",
    text_muted="#8FA3C7",
    success="#10B981",
    warning="#F59E0B",
    danger="#EF4444",
)

MIDNIGHT_VIOLET = ThemePalette(
    bg_primary="#070510",
    bg_surface="#100C1E",
    bg_glass="#18122B",
    border_subtle="#2C214D",
    accent_cyan="#38BDF8",
    accent_violet="#A855F7",
    text_primary="#F3E8FF",
    text_muted="#A594C7",
    success="#22C55E",
    warning="#FBBF24",
    danger="#F43F5E",
)


def get_palette(theme_name: str = "obsidian_cyan") -> ThemePalette:
    return MIDNIGHT_VIOLET if theme_name == "midnight_violet" else OBSIDIAN_CYAN


def build_stylesheet(theme_name: str = "obsidian_cyan") -> str:
    p = get_palette(theme_name)
    return f"""
    QMainWindow, QWidget#AurixRoot, QDialog, QScrollArea, QWidget#ScrollContainer {{
        background-color: {p.bg_primary};
        color: {p.text_primary};
        font-family: 'Segoe UI', 'Inter', sans-serif;
        font-size: 13px;
    }}
    QLabel, QCheckBox, QRadioButton {{
        color: {p.text_primary};
        background: transparent;
    }}
    QCheckBox::indicator {{
        width: 16px;
        height: 16px;
        border: 1px solid {p.border_subtle};
        border-radius: 4px;
        background-color: {p.bg_surface};
    }}
    QCheckBox::indicator:checked {{
        background-color: {p.accent_cyan};
        border-color: {p.accent_cyan};
    }}
    QScrollArea {{
        border: none;
    }}
    QProgressBar {{
        background-color: {p.bg_surface};
        border: 1px solid {p.border_subtle};
        border-radius: 6px;
        text-align: center;
        color: {p.text_primary};
        min-height: 16px;
    }}
    QProgressBar::chunk {{
        background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {p.accent_cyan}, stop:1 {p.accent_violet});
        border-radius: 5px;
    }}
    QFrame#NavSidebar {{
        background-color: {p.bg_surface};
        border-right: 1px solid {p.border_subtle};
    }}
    QFrame#GlassCard, QGroupBox {{
        background-color: rgba(17, 24, 41, 220);
        border: 1px solid {p.border_subtle};
        border-radius: 14px;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        left: 14px;
        padding: 0 6px;
        color: {p.accent_cyan};
        font-weight: 600;
    }}
    QLabel#PageTitle {{
        font-size: 20px;
        font-weight: 700;
        color: {p.text_primary};
    }}
    QLabel#SectionHeading {{
        font-size: 14px;
        font-weight: 600;
        color: {p.accent_cyan};
    }}
    QLabel#MutedLabel {{
        color: {p.text_muted};
        font-size: 12px;
    }}
    QLabel#ObservationBanner {{
        background-color: rgba(239, 68, 68, 40);
        border: 1px solid {p.danger};
        border-radius: 10px;
        color: #FECACA;
        font-weight: 600;
        padding: 8px 14px;
    }}
    QPushButton {{
        background-color: {p.bg_glass};
        color: {p.text_primary};
        border: 1px solid {p.border_subtle};
        border-radius: 9px;
        padding: 7px 14px;
        font-weight: 600;
    }}
    QPushButton:hover {{
        border-color: {p.accent_cyan};
        background-color: #16223A;
    }}
    QPushButton#NavBtn {{
        text-align: left;
        padding: 10px 14px;
        border-radius: 10px;
        border: 1px solid transparent;
        background-color: transparent;
        color: {p.text_muted};
        font-size: 13px;
    }}
    QPushButton#NavBtn[active="true"] {{
        background-color: rgba(0, 240, 255, 22);
        border: 1px solid {p.accent_cyan};
        color: {p.text_primary};
    }}
    QPushButton#PrimaryBtn {{
        background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 {p.accent_cyan}, stop:1 {p.accent_violet});
        color: #030712;
        border: none;
        font-weight: 700;
    }}
    QPushButton#DangerBtn {{
        background-color: rgba(239, 68, 68, 35);
        border: 1px solid {p.danger};
        color: #FCA5A5;
    }}
    QLineEdit, QTextEdit, QPlainTextEdit, QComboBox, QSpinBox, QDoubleSpinBox {{
        background-color: {p.bg_surface};
        color: {p.text_primary};
        border: 1px solid {p.border_subtle};
        border-radius: 8px;
        padding: 6px 10px;
    }}
    QLineEdit:focus, QTextEdit:focus, QComboBox:focus {{
        border-color: {p.accent_cyan};
    }}
    QListWidget, QTableWidget, QTreeWidget {{
        background-color: {p.bg_surface};
        color: {p.text_primary};
        border: 1px solid {p.border_subtle};
        border-radius: 10px;
        alternate-background-color: #0E1525;
    }}
    QHeaderView::section {{
        background-color: {p.bg_glass};
        color: {p.accent_cyan};
        border: none;
        padding: 6px;
        font-weight: 600;
    }}
    QTabWidget::pane {{
        border: 1px solid {p.border_subtle};
        border-radius: 10px;
        background-color: {p.bg_surface};
    }}
    QTabBar::tab {{
        background-color: {p.bg_glass};
        color: {p.text_muted};
        padding: 8px 16px;
        border-top-left-radius: 8px;
        border-top-right-radius: 8px;
        margin-right: 4px;
    }}
    QTabBar::tab:selected {{
        color: {p.accent_cyan};
        border-bottom: 2px solid {p.accent_cyan};
    }}
    QScrollBar:vertical {{
        background: {p.bg_primary};
        width: 8px;
        border-radius: 4px;
    }}
    QScrollBar::handle:vertical {{
        background: {p.border_subtle};
        border-radius: 4px;
    }}
    """
