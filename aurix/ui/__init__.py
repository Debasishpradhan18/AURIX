"""AURIX M8 Desktop UI, Settings, Shortcuts & Event Bridge package."""

from aurix.ui.events import CoreVisualState, UiEvent, UiEventBus, derive_core_state
from aurix.ui.settings_store import (
    UiSettings,
    load_ui_settings,
    mask_secret,
    save_ui_settings,
    set_windows_startup,
)
from aurix.ui.shortcuts import (
    Win32GlobalHotkeyBridge,
    detect_shortcut_conflicts,
    normalize_shortcut,
    parse_shortcut,
)

__all__ = [
    "CoreVisualState",
    "UiEvent",
    "UiEventBus",
    "UiSettings",
    "Win32GlobalHotkeyBridge",
    "derive_core_state",
    "detect_shortcut_conflicts",
    "load_ui_settings",
    "mask_secret",
    "normalize_shortcut",
    "parse_shortcut",
    "save_ui_settings",
    "set_windows_startup",
]
