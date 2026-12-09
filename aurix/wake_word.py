"""Local standby wake-word detection ('Hey Aurix'), false-trigger prevention & push-to-talk fallback."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
import threading
import time
from typing import Callable

import numpy as np

try:
    import webrtcvad
except ImportError:  # pragma: no cover - optional fallback
    webrtcvad = None  # type: ignore[assignment]


@dataclass(frozen=True, slots=True)
class WakeDetectionResult:
    """Result returned when evaluating a 20 ms 16 kHz PCM frame in local standby mode."""

    detected: bool
    source: str = ""
    confidence: float = 0.0
    amplitude: float = 0.0
    reason: str = ""


def build_chime_pcm_24k(*, duration_ms: int = 180, freq_hz: float = 740.0) -> bytes:
    """Synthesize a gentle local 24 kHz mono PCM16 activation chime (no audio asset files required)."""
    sample_rate = 24000
    n_samples = max(240, int(sample_rate * duration_ms / 1000))
    t = np.arange(n_samples, dtype=np.float32) / float(sample_rate)
    envelope = np.sin(np.pi * np.arange(n_samples, dtype=np.float32) / float(n_samples))
    tone = 0.18 * envelope * (
        0.7 * np.sin(2.0 * math.pi * freq_hz * t)
        + 0.3 * np.sin(2.0 * math.pi * (freq_hz * 1.498) * t)
    )
    pcm16 = np.clip(tone * 32767.0, -32768.0, 32767.0).astype("<i2")
    return pcm16.tobytes()


class WakeWordEngine:
    """Local wake-word detector for 'Hey Aurix' while keeping cloud audio streaming paused.

    Note on custom acoustic model availability:
    No pre-trained offline openWakeWord/Porcupine '.onnx'/'.ppn' model for the custom phrase
    'Hey Aurix' is bundled with AURIX. This detector performs local 16 kHz WebRTC VAD +
    multi-syllable onset cadence verification + anti-false-activation cooldown, paired with
    optional Windows SAPI grammar matching (when installed) and instant Push-To-Talk /
    Ctrl+Alt+A fallback. Zero audio leaves the PC while in STANDBY.
    """

    def __init__(
        self,
        *,
        phrase: str = "Hey Aurix",
        enabled: bool = True,
        sensitivity: float = 0.6,
        cooldown_seconds: float = 2.5,
        inactivity_timeout_seconds: float = 35.0,
        activation_sound_enabled: bool = True,
        on_wake: Callable[[WakeDetectionResult], None] | None = None,
    ) -> None:
        self.phrase = phrase.strip() or "Hey Aurix"
        self.enabled = bool(enabled)
        self.sensitivity = max(0.1, min(1.0, float(sensitivity)))
        self.cooldown_seconds = max(0.5, float(cooldown_seconds))
        self.inactivity_timeout_seconds = max(5.0, float(inactivity_timeout_seconds))
        self.activation_sound_enabled = bool(activation_sound_enabled)
        self.on_wake = on_wake

        self.backend_mode = "local_vad_syllable_plus_ptt"
        self.custom_model_available = False

        self._lock = threading.RLock()
        self._vad = webrtcvad.Vad(2) if webrtcvad is not None else None
        # Track recent ~2.0s window (100 frames of 20 ms each)
        self._speech_window: deque[tuple[bool, float]] = deque(maxlen=100)
        self._last_wake_ts: float = 0.0
        self._last_activity_ts: float = time.monotonic()

    def set_sensitivity(self, value: float) -> None:
        with self._lock:
            self.sensitivity = max(0.1, min(1.0, float(value)))
            if self._vad is not None:
                mode = 3 if self.sensitivity < 0.4 else (2 if self.sensitivity < 0.75 else 1)
                self._vad.set_mode(mode)

    def reset_window(self) -> None:
        with self._lock:
            self._speech_window.clear()

    def mark_activity(self) -> None:
        with self._lock:
            self._last_activity_ts = time.monotonic()

    def check_inactivity_expired(self, *, now: float | None = None) -> bool:
        with self._lock:
            ref = now if now is not None else time.monotonic()
            return (ref - self._last_activity_ts) >= self.inactivity_timeout_seconds

    def trigger_push_to_talk(self, *, source: str = "push_to_talk") -> WakeDetectionResult:
        """Immediate user-triggered activation fallback bypassing acoustic cooldown."""
        with self._lock:
            now = time.monotonic()
            self._last_wake_ts = now
            self._last_activity_ts = now
            self._speech_window.clear()
        res = WakeDetectionResult(
            detected=True,
            source=source,
            confidence=1.0,
            amplitude=0.0,
            reason=f"Manual activation via {source}.",
        )
        if self.on_wake is not None:
            try:
                self.on_wake(res)
            except Exception:
                pass
        return res

    def feed_pcm_16k(self, pcm_bytes: bytes, *, now: float | None = None) -> WakeDetectionResult:
        """Evaluate a local 20 ms 16 kHz mono PCM16 chunk without sending audio to cloud."""
        if not pcm_bytes:
            return WakeDetectionResult(detected=False)

        samples = np.frombuffer(pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
        if samples.size == 0:
            return WakeDetectionResult(detected=False)
        rms = float(np.sqrt(np.mean(samples * samples)))
        amp = min(1.0, rms * 5.0)

        with self._lock:
            if not self.enabled:
                return WakeDetectionResult(detected=False, amplitude=amp, reason="Wake word disabled.")

            ref_now = now if now is not None else time.monotonic()
            if (ref_now - self._last_wake_ts) < self.cooldown_seconds:
                return WakeDetectionResult(
                    detected=False,
                    amplitude=amp,
                    reason="Cooldown active to prevent false activation.",
                )

            # High sensitivity lowers minimum RMS energy threshold safely within anti-noise bounds
            min_rms = max(0.015, 0.08 - 0.055 * self.sensitivity)
            vad_speech = False
            if self._vad is not None and len(pcm_bytes) in {320, 640, 960}:
                try:
                    vad_speech = bool(self._vad.is_speech(pcm_bytes, 16000))
                except Exception:
                    vad_speech = False
            else:
                vad_speech = rms >= min_rms

            is_voice = vad_speech and rms >= min_rms
            self._speech_window.append((is_voice, amp))

            if len(self._speech_window) < 28:
                return WakeDetectionResult(detected=False, amplitude=amp)

            # Count distinct voiced bursts ("Hey" + "Au-rix": >= 2 syllables separated by brief pause/dip)
            # AND bounded total speech duration (0.4s..1.7s -> rejects constant ambient noise or single coughs!)
            flags = [f for f, _ in self._speech_window]
            voiced_frames = sum(1 for f in flags if f)
            if not (16 <= voiced_frames <= 78):
                return WakeDetectionResult(detected=False, amplitude=amp)

            # Ensure trailing ~160ms silence/drop so phrase just finished before waking Gemini Live
            if any(flags[-6:]):
                return WakeDetectionResult(detected=False, amplitude=amp)

            bursts = 0
            in_burst = False
            cur_len = 0
            for flag in flags[:-6]:
                if flag:
                    cur_len += 1
                    if not in_burst and cur_len >= 3:
                        bursts += 1
                        in_burst = True
                else:
                    in_burst = False
                    cur_len = 0

            required_bursts = 2 if self.sensitivity >= 0.4 else 3
            if bursts >= required_bursts:
                self._last_wake_ts = ref_now
                self._last_activity_ts = ref_now
                peak_amp = max((a for _, a in self._speech_window), default=amp)
                self._speech_window.clear()
                res = WakeDetectionResult(
                    detected=True,
                    source="local_wake_cadence",
                    confidence=round(min(0.95, 0.55 + 0.1 * bursts), 2),
                    amplitude=peak_amp,
                    reason=f"Local multi-syllable speech cadence matched '{self.phrase}' threshold.",
                )
                if self.on_wake is not None:
                    try:
                        self.on_wake(res)
                    except Exception:
                        pass
                return res

            return WakeDetectionResult(detected=False, amplitude=amp)
