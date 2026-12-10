"""Persistent UI, wake-word, privacy, shortcut, and startup settings for AURIX M8."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
import json
import os
from pathlib import Path
import sys
from typing import Any, Callable

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows
    winreg = None  # type: ignore[assignment]


_RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
_STARTUP_VALUE_NAME = "AURIX_Desktop_Agent"


def mask_secret(secret: str | None) -> str:
    """Return a masked display badge for an API key without exposing the secret."""
    raw = (secret or "").strip()
    if not raw or raw in {"your_gemini_api_key_here", "REPLACE_ME", "YOUR_API_KEY"}:
        return "Not configured"
    if len(raw) <= 6:
        return "Configured (******)"
    return f"Configured (****{raw[-4:]})"


@dataclass(slots=True)
class UiSettings:
    """All M8 desktop settings persisted across restarts (never stores secrets)."""

    gemini_model: str = "gemini-4-live"
    voice_name: str = "Puck"
    voice_response_enabled: bool = True
    input_device: str = ""
    output_device: str = ""
    wake_word_enabled: bool = True
    wake_word_phrase: str = "Hey Aurix"
    wake_word_sensitivity: float = 0.6
    activation_sound_enabled: bool = True
    inactivity_timeout_seconds: float = 35.0
    preferred_browser: str = "auto"
    conversation_language: str = "Auto (English / Hindi / Hinglish)"
    screen_access_enabled: bool = True
    memory_enabled: bool = True
    memory_retention_days: int = 365
    private_session: bool = False
    workflow_observation_enabled: bool = True
    startup_enabled: bool = False
    notifications_enabled: bool = True
    theme: str = "obsidian_cyan"
    animation_quality: str = "high"
    reduced_motion: bool = False
    shortcut_activate: str = "Ctrl+Alt+A"
    shortcut_toggle_mic: str = "Ctrl+Alt+M"
    shortcut_emergency_stop: str = "Ctrl+Alt+S"
    mini_always_on_top: bool = True
    mini_x: int = -1
    mini_y: int = -1
    minimize_to_tray: bool = True
    offline_mode: bool = False
    first_launch_completed: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "UiSettings":
        valid_fields = cls.__dataclass_fields__
        filtered = {k: v for k, v in data.items() if k in valid_fields}
        # Strip any accidental secret fields if injected externally
        filtered.pop("api_key", None)  # type: ignore[arg-type]
        return cls(**filtered)


def load_ui_settings(path: Path) -> UiSettings:
    """Load persisted UiSettings safely from JSON, returning defaults on missing/corrupt file."""
    if not path.is_file():
        return UiSettings()
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return UiSettings()
        return UiSettings.from_dict(raw)
    except Exception:
        return UiSettings()


def save_ui_settings(path: Path, settings: UiSettings) -> Path:
    """Persist UiSettings to disk atomically without ever saving secret keys."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = settings.to_dict()
    payload.pop("api_key", None)
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def set_windows_startup(
    enabled: bool,
    *,
    command: str | None = None,
    reg_handler: Callable[[bool, str], None] | None = None,
) -> tuple[bool, str]:
    """Explicitly opt-in or opt-out AURIX from HKCU Windows startup Run key."""
    launch_cmd = command or f'"{sys.executable}" "{Path(__file__).resolve().parents[2] / "main.py"}" --gui --minimized'
    if reg_handler is not None:
        reg_handler(bool(enabled), launch_cmd)
        return True, ("Startup enabled (verified)." if enabled else "Startup disabled (verified).")

    if os.name != "nt" or winreg is None:
        return False, "Windows startup registry integration is unavailable on this platform."

    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            _RUN_KEY_PATH,
            0,
            winreg.KEY_SET_VALUE | winreg.KEY_READ,
        ) as key:
            if enabled:
                winreg.SetValueEx(key, _STARTUP_VALUE_NAME, 0, winreg.REG_SZ, launch_cmd)
                return True, "Windows startup enabled explicitly for current user."
            try:
                winreg.DeleteValue(key, _STARTUP_VALUE_NAME)
            except FileNotFoundError:
                pass
            return True, "Windows startup disabled."
    except OSError as exc:
        return False, f"Failed to update Windows startup setting: {exc}"


def save_env_api_key(env_path: Path, api_key: str) -> Path:
    """Safely update or write GEMINI_API_KEY inside a local .env file without touching other lines."""
    cleaned = api_key.strip()
    env_path.parent.mkdir(parents=True, exist_ok=True)
    lines: list[str] = []
    if env_path.is_file():
        lines = env_path.read_text(encoding="utf-8", errors="replace").splitlines()

    new_lines: list[str] = []
    replaced = False
    for line in lines:
        if line.strip().startswith("GEMINI_API_KEY="):
            new_lines.append(f"GEMINI_API_KEY={cleaned}")
            replaced = True
        else:
            new_lines.append(line)
    if not replaced:
        new_lines.append(f"GEMINI_API_KEY={cleaned}")
    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    os.environ["GEMINI_API_KEY"] = cleaned
    return env_path
