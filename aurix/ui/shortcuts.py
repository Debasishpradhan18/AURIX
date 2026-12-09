"""Configurable Win32 global keyboard shortcuts with conflict detection."""

from __future__ import annotations

import ctypes
import os
import re
from typing import Callable


MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008
MOD_NOREPEAT = 0x4000
WM_HOTKEY = 0x0312

_SPECIAL_VKS: dict[str, int] = {
    "SPACE": 0x20,
    "TAB": 0x09,
    "ESC": 0x1B,
    "ESCAPE": 0x1B,
    "ENTER": 0x0D,
    "RETURN": 0x0D,
    "BACKSPACE": 0x08,
    "UP": 0x26,
    "DOWN": 0x28,
    "LEFT": 0x25,
    "RIGHT": 0x27,
    **{f"F{i}": 0x70 + (i - 1) for i in range(1, 13)},
}


def normalize_shortcut(combo: str) -> str:
    """Normalize shortcut casing/ordering e.g. 'alt + ctrl + a' -> 'Ctrl+Alt+A'."""
    parts = [p.strip().upper() for p in re.split(r"\s*\+\s*", combo.strip()) if p.strip()]
    if not parts:
        return ""
    mods: list[str] = []
    key: str = ""
    for p in parts:
        if p in {"CTRL", "CONTROL"}:
            if "Ctrl" not in mods:
                mods.append("Ctrl")
        elif p == "ALT":
            if "Alt" not in mods:
                mods.append("Alt")
        elif p == "SHIFT":
            if "Shift" not in mods:
                mods.append("Shift")
        elif p in {"WIN", "SUPER"}:
            if "Win" not in mods:
                mods.append("Win")
        else:
            key = p.upper()
    ordered_mods = [m for m in ("Ctrl", "Alt", "Shift", "Win") if m in mods]
    if not key:
        return ""
    return "+".join([*ordered_mods, key])


def parse_shortcut(combo: str) -> tuple[int, int]:
    """Parse a shortcut string into (win32_modifiers, virtual_key_code); raises ValueError if invalid."""
    norm = normalize_shortcut(combo)
    if not norm:
        raise ValueError(f"Invalid shortcut '{combo}'. Example: Ctrl+Alt+A")
    parts = norm.split("+")
    key_tok = parts[-1]
    mod_flags = MOD_NOREPEAT
    for m in parts[:-1]:
        if m == "Ctrl":
            mod_flags |= MOD_CONTROL
        elif m == "Alt":
            mod_flags |= MOD_ALT
        elif m == "Shift":
            mod_flags |= MOD_SHIFT
        elif m == "Win":
            mod_flags |= MOD_WIN

    if mod_flags == MOD_NOREPEAT:
        raise ValueError(f"Global shortcut '{combo}' must include at least one modifier (Ctrl/Alt/Shift).")

    if key_tok in _SPECIAL_VKS:
        return mod_flags, _SPECIAL_VKS[key_tok]
    if len(key_tok) == 1 and ("A" <= key_tok <= "Z" or "0" <= key_tok <= "9"):
        return mod_flags, ord(key_tok)
    raise ValueError(f"Unsupported key '{key_tok}' in shortcut '{combo}'.")


def detect_shortcut_conflicts(shortcuts: dict[str, str]) -> list[str]:
    """Detect invalid syntax or duplicate normalized bindings across configured shortcuts."""
    seen: dict[str, str] = {}
    errors: list[str] = []
    for action_name, raw in shortcuts.items():
        try:
            parse_shortcut(raw)
        except ValueError as exc:
            errors.append(f"{action_name}: {exc}")
            continue
        norm = normalize_shortcut(raw)
        if norm in seen:
            errors.append(
                f"Shortcut conflict: '{norm}' is assigned to both '{seen[norm]}' and '{action_name}'."
            )
        else:
            seen[norm] = action_name
    return errors


class Win32GlobalHotkeyBridge:
    """Registers Win32 global hotkeys against a native window HWND cleanly."""

    def __init__(self) -> None:
        self._callbacks: dict[int, Callable[[], None]] = {}
        self._hwnd: int = 0
        self._next_id = 0xA100

    def register_all(
        self,
        hwnd: int,
        bindings: dict[str, tuple[str, Callable[[], None]]],
    ) -> list[str]:
        """Register hotkey bindings and return any OS conflict warnings."""
        self.unregister_all()
        self._hwnd = int(hwnd)
        warnings: list[str] = []

        conflict_errors = detect_shortcut_conflicts({k: v[0] for k, v in bindings.items()})
        if conflict_errors:
            return conflict_errors

        if os.name != "nt" or not self._hwnd:
            return []

        user32 = ctypes.windll.user32
        for action_name, (combo, callback) in bindings.items():
            mods, vk = parse_shortcut(combo)
            hotkey_id = self._next_id
            self._next_id += 1
            ok = bool(user32.RegisterHotKey(self._hwnd, hotkey_id, mods, vk))
            if ok:
                self._callbacks[hotkey_id] = callback
            else:
                warnings.append(
                    f"Global shortcut '{combo}' for '{action_name}' is already in use by another app."
                )
        return warnings

    def handle_native_wm_hotkey(self, hotkey_id: int) -> bool:
        cb = self._callbacks.get(int(hotkey_id))
        if cb is None:
            return False
        try:
            cb()
        except Exception:
            pass
        return True

    def unregister_all(self) -> None:
        if os.name == "nt" and self._hwnd:
            user32 = ctypes.windll.user32
            for hotkey_id in list(self._callbacks):
                try:
                    user32.UnregisterHotKey(self._hwnd, hotkey_id)
                except Exception:
                    pass
        self._callbacks.clear()
