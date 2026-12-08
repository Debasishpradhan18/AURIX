"""Configuration loading and safe validation for AURIX."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Literal

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - fallback when dotenv is absent
    def load_dotenv(*_args: object, **_kwargs: object) -> bool:
        return False


DuplexMode = Literal["half_duplex", "auto", "full_duplex"]
VALID_DUPLEX_MODES: frozenset[str] = frozenset({"half_duplex", "auto", "full_duplex"})

DEFAULT_SYSTEM_INSTRUCTION = (
    "You are AURIX, a concise, professional Windows desktop voice assistant. "
    "Respond naturally in the user's spoken language (including English, Hindi, or Hinglish). "
    "Use the registered tools whenever the user asks to open an allowed app, check the local time, "
    "or create a text note. Never invent tool results or claim an action succeeded unless the tool "
    "response confirms it. If an app launch returns status 'unverified', describe it honestly as a "
    "launch attempt whose window visibility was not independently verified. Ask brief clarifying "
    "questions only when required information is missing or ambiguous."
)

_PLACEHOLDER_KEYS = frozenset({"", "your_gemini_api_key_here", "REPLACE_ME", "YOUR_API_KEY"})


def _parse_bool(raw: str | None, default: bool) -> bool:
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(raw: str | None, default: int) -> int:
    if raw is None or not raw.strip():
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


@dataclass(slots=True)
class AurixConfig:
    """Runtime settings loaded from environment variables."""

    api_key: str = ""
    model: str = "gemini-4-live"
    api_version: str = "v1beta"
    workspace_dir: Path = Path("workspace")
    input_sample_rate: int = 16000
    output_sample_rate: int = 24000
    channels: int = 1
    # 320 samples = 20 ms at 16 kHz (native frame size for WebRTC VAD & AEC).
    audio_chunk_frames: int = 320
    max_input_queue_chunks: int = 128
    max_playback_chunks: int = 256
    tool_timeout_seconds: float = 10.0
    max_reconnect_attempts: int = 2
    duplex_mode: str = "half_duplex"
    input_device: str = ""
    output_device: str = ""
    vad_aggressiveness: int = 2
    speech_hold_ms: int = 350
    aec_filter_taps: int = 512
    aec_max_delay_ms: int = 250
    noise_suppression: bool = True
    system_instruction: str = DEFAULT_SYSTEM_INSTRUCTION

    @classmethod
    def from_env(cls, env_path: Path | None = None, *, load_file: bool = True) -> "AurixConfig":
        """Build configuration from .env (if present) and environment variables."""
        if load_file:
            if env_path is not None:
                load_dotenv(dotenv_path=env_path, override=False)
            else:
                load_dotenv(override=False)

        workspace_raw = os.environ.get("AURIX_WORKSPACE", "workspace").strip() or "workspace"
        model_raw = os.environ.get("GEMINI_LIVE_MODEL", "gemini-4-live").strip() or "gemini-4-live"
        api_version_raw = os.environ.get("GEMINI_API_VERSION", "v1beta").strip() or "v1beta"
        api_key_raw = os.environ.get("GEMINI_API_KEY", "").strip()
        duplex_raw = os.environ.get("AURIX_DUPLEX_MODE", "half_duplex").strip().lower() or "half_duplex"

        return cls(
            api_key=api_key_raw,
            model=model_raw,
            api_version=api_version_raw,
            workspace_dir=Path(workspace_raw).expanduser(),
            duplex_mode=duplex_raw,
            input_device=os.environ.get("AURIX_INPUT_DEVICE", "").strip(),
            output_device=os.environ.get("AURIX_OUTPUT_DEVICE", "").strip(),
            vad_aggressiveness=_parse_int(os.environ.get("AURIX_VAD_AGGRESSIVENESS"), 2),
            speech_hold_ms=_parse_int(os.environ.get("AURIX_SPEECH_HOLD_MS"), 350),
            aec_filter_taps=_parse_int(os.environ.get("AURIX_AEC_FILTER_TAPS"), 512),
            aec_max_delay_ms=_parse_int(os.environ.get("AURIX_AEC_MAX_DELAY_MS"), 250),
            noise_suppression=_parse_bool(os.environ.get("AURIX_NOISE_SUPPRESSION"), True),
        )

    def validate_for_live(self) -> list[str]:
        """Return user-friendly configuration errors without exposing secret values."""
        errors: list[str] = []
        if self.api_key in _PLACEHOLDER_KEYS:
            errors.append(
                "GEMINI_API_KEY is missing or still set to a placeholder. "
                "Copy .env.example to .env and set your own GEMINI_API_KEY locally."
            )
        if not self.model:
            errors.append("GEMINI_LIVE_MODEL must not be empty.")
        if self.input_sample_rate <= 0 or self.output_sample_rate <= 0:
            errors.append("Audio sample rates must be positive integers.")
        if self.max_input_queue_chunks <= 0 or self.max_playback_chunks <= 0:
            errors.append("Audio queue bounds must be positive integers.")
        if self.duplex_mode not in VALID_DUPLEX_MODES:
            errors.append(
                f"AURIX_DUPLEX_MODE='{self.duplex_mode}' is invalid. "
                f"Choose one of: {', '.join(sorted(VALID_DUPLEX_MODES))}."
            )
        if not 0 <= self.vad_aggressiveness <= 3:
            errors.append("AURIX_VAD_AGGRESSIVENESS must be between 0 and 3.")
        if self.speech_hold_ms < 0:
            errors.append("AURIX_SPEECH_HOLD_MS must be non-negative.")
        if self.aec_filter_taps <= 0 or self.aec_max_delay_ms < 0:
            errors.append("AEC filter taps must be positive and max delay non-negative.")
        return errors

    def safe_summary(self) -> dict[str, object]:
        """Return a log-safe configuration summary with no secrets."""
        return {
            "api_key_configured": self.api_key not in _PLACEHOLDER_KEYS,
            "model": self.model,
            "api_version": self.api_version,
            "workspace_dir": str(self.workspace_dir),
            "input_sample_rate": self.input_sample_rate,
            "output_sample_rate": self.output_sample_rate,
            "duplex_mode": self.duplex_mode,
            "input_device": self.input_device or "default",
            "output_device": self.output_device or "default",
            "vad_aggressiveness": self.vad_aggressiveness,
            "speech_hold_ms": self.speech_hold_ms,
            "noise_suppression": self.noise_suppression,
        }
