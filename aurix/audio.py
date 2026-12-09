"""Bounded 16 kHz input / 24 kHz output audio I/O, device selection, AEC/VAD, and states."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
from enum import Enum
import logging
import threading
from typing import Any, Callable, Literal

try:
    import sounddevice as sd
except ImportError:  # pragma: no cover - handled cleanly at runtime
    sd = None  # type: ignore[assignment]

from aurix.dsp import AudioProcessorPipeline, ProcessedAudioFrame

logger = logging.getLogger("aurix.audio")


class AudioDeviceError(RuntimeError):
    """Raised when audio hardware or a requested audio device cannot be opened."""


class AudioState(str, Enum):
    """Explicit audio pipeline lifecycle states."""

    IDLE = "IDLE"
    LISTENING = "LISTENING"
    THINKING = "THINKING"
    SPEAKING = "SPEAKING"
    INTERRUPTED = "INTERRUPTED"
    MUTED = "MUTED"


@dataclass(frozen=True, slots=True)
class AudioDeviceInfo:
    """Metadata describing an available input or output audio device."""

    index: int
    name: str
    hostapi_name: str
    max_input_channels: int
    max_output_channels: int
    default_samplerate: float


def list_audio_devices(backend: Any | None = None) -> list[AudioDeviceInfo]:
    """Return available audio devices from sounddevice (or an injected backend)."""
    dev_backend = backend if backend is not None else sd
    if dev_backend is None or not hasattr(dev_backend, "query_devices"):
        return []

    try:
        raw_devices = dev_backend.query_devices()
        hostapis = (
            dev_backend.query_hostapis() if hasattr(dev_backend, "query_hostapis") else []
        )
    except Exception as exc:
        raise AudioDeviceError(f"Failed to query audio devices: {exc}") from exc

    results: list[AudioDeviceInfo] = []
    for idx, dev in enumerate(raw_devices):
        host_idx = int(dev.get("hostapi", -1))
        host_name = ""
        if 0 <= host_idx < len(hostapis):
            host_name = str(hostapis[host_idx].get("name", ""))
        results.append(
            AudioDeviceInfo(
                index=idx,
                name=str(dev.get("name", f"Device {idx}")),
                hostapi_name=host_name,
                max_input_channels=int(dev.get("max_input_channels", 0)),
                max_output_channels=int(dev.get("max_output_channels", 0)),
                default_samplerate=float(dev.get("default_samplerate", 0.0)),
            )
        )
    return results


def resolve_audio_device(
    spec: str | int | None,
    *,
    kind: Literal["input", "output"],
    backend: Any | None = None,
) -> int | None:
    """Resolve a user-configured device index or name substring to a device index."""
    if spec is None or (isinstance(spec, str) and not spec.strip()):
        return None

    devices = list_audio_devices(backend=backend)
    if not devices:
        raise AudioDeviceError(
            f"Cannot select {kind} device '{spec}': no audio devices could be queried."
        )

    channel_attr = "max_input_channels" if kind == "input" else "max_output_channels"
    valid_devices = [d for d in devices if getattr(d, channel_attr) > 0]

    raw = str(spec).strip()
    if isinstance(spec, int) or raw.isdigit():
        idx = int(raw)
        for dev in valid_devices:
            if dev.index == idx:
                return dev.index
        available = ", ".join(f"{d.index}:{d.name}" for d in valid_devices) or "none"
        raise AudioDeviceError(
            f"Requested {kind} device index {idx} is unavailable. Available {kind} devices: {available}"
        )

    needle = raw.lower()
    exact = [d for d in valid_devices if d.name.lower() == needle]
    matches = exact or [d for d in valid_devices if needle in d.name.lower()]
    if not matches:
        available = ", ".join(f"{d.index}:{d.name}" for d in valid_devices) or "none"
        raise AudioDeviceError(
            f"No {kind} device matching '{raw}'. Available {kind} devices: {available}"
        )

    # Prefer Windows WASAPI when multiple host APIs expose the same physical device name.
    wasapi = [d for d in matches if "wasapi" in d.hostapi_name.lower()]
    return (wasapi[0] if wasapi else matches[0]).index


class AudioIO:
    """Manages local microphone capture, bounded speaker playback, AEC, noise suppression, and VAD."""

    def __init__(
        self,
        *,
        input_sample_rate: int = 16000,
        output_sample_rate: int = 24000,
        channels: int = 1,
        chunk_frames: int = 320,
        max_input_chunks: int = 128,
        max_playback_chunks: int = 256,
        input_device: str | int | None = None,
        output_device: str | int | None = None,
        duplex_mode: str = "half_duplex",
        speech_hold_ms: int = 350,
        vad_aggressiveness: int = 2,
        aec_filter_taps: int = 512,
        aec_max_delay_ms: int = 250,
        noise_suppression: bool = True,
        backend: Any | None = None,
        on_error: Callable[[str], None] | None = None,
        on_amplitude: Callable[[float, str], None] | None = None,
    ) -> None:
        self.input_sample_rate = input_sample_rate
        self.output_sample_rate = output_sample_rate
        self.channels = channels
        self.chunk_frames = chunk_frames
        self.max_input_chunks = max_input_chunks
        self.max_playback_chunks = max_playback_chunks
        self.input_device = input_device
        self.output_device = output_device
        self.duplex_mode = duplex_mode
        self.speech_hold_ms = speech_hold_ms
        self._backend = backend if backend is not None else sd
        self._on_error = on_error
        self._on_amplitude = on_amplitude

        self.dsp = AudioProcessorPipeline(
            input_sample_rate=input_sample_rate,
            output_sample_rate=output_sample_rate,
            vad_aggressiveness=vad_aggressiveness,
            aec_filter_taps=aec_filter_taps,
            aec_max_delay_ms=aec_max_delay_ms,
            noise_suppression=noise_suppression,
        )

        self._loop: asyncio.AbstractEventLoop | None = None
        self._input_queue: asyncio.Queue[bytes] | None = None
        self._playback_lock = threading.Lock()
        self._playback_chunks: deque[bytes] = deque(maxlen=max_playback_chunks)
        self._partial_chunk = b""

        self._muted = False
        self._running = False
        self._input_stream: Any = None
        self._output_stream: Any = None
        self.resolved_input_device: int | None = None
        self.resolved_output_device: int | None = None

    @property
    def is_muted(self) -> bool:
        """Return True if microphone capture is muted locally."""
        return self._muted

    @property
    def is_running(self) -> bool:
        """Return True if audio streams are currently active."""
        return self._running

    @property
    def playback_chunk_count(self) -> int:
        """Return number of queued playback chunks (thread-safe)."""
        with self._playback_lock:
            return len(self._playback_chunks)

    def is_playback_active(self) -> bool:
        """Return True while speaker buffer is draining or within acoustic tail holdover."""
        with self._playback_lock:
            queued = bool(self._playback_chunks) or bool(self._partial_chunk)
        if queued:
            return True
        return self.dsp.reference.has_recent_activity(self.speech_hold_ms)

    def should_gate_mic(self) -> bool:
        """Return True if outgoing mic audio should be suppressed right now."""
        if self._muted:
            return True
        if self.duplex_mode == "half_duplex":
            return self.is_playback_active()
        if self.duplex_mode == "auto":
            return self.is_playback_active() and not self.dsp.aec.is_reliable
        return False

    def set_muted(self, muted: bool) -> None:
        """Mute or unmute microphone capture locally and discard buffered mic audio when muted."""
        self._muted = bool(muted)
        if self._muted and self._input_queue is not None:
            while not self._input_queue.empty():
                try:
                    self._input_queue.get_nowait()
                except asyncio.QueueEmpty:
                    break

    def clear_playback(self) -> int:
        """Immediately drop all buffered speaker audio (used on interruption or emergency stop)."""
        with self._playback_lock:
            dropped = len(self._playback_chunks)
            self._playback_chunks.clear()
            self._partial_chunk = b""
        self.dsp.reference.mark_silent()
        return dropped

    def enqueue_playback(self, pcm_bytes: bytes) -> None:
        """Append 24 kHz 16-bit PCM bytes into the bounded playback ring buffer."""
        if not pcm_bytes:
            return
        with self._playback_lock:
            # deque(maxlen=...) automatically drops the oldest chunk if saturated.
            self._playback_chunks.append(bytes(pcm_bytes))

    def _enqueue_input_from_callback(self, chunk: bytes) -> None:
        """Run on the asyncio event loop thread to enqueue mic audio without blocking."""
        if self._muted or not self._running or self._input_queue is None:
            return
        if self._input_queue.full():
            try:
                self._input_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            self._input_queue.put_nowait(chunk)
        except asyncio.QueueFull:
            pass

    def _input_callback(self, indata: Any, _frames: int, _time_info: Any, status: Any) -> None:
        """Audio thread callback for microphone capture."""
        if status and self._on_error is not None:
            logger.debug("Audio input status: %s", status)
        if self._muted or not self._running or self._loop is None:
            return
        raw = bytes(indata)
        if not raw:
            return
        try:
            self._loop.call_soon_threadsafe(self._enqueue_input_from_callback, raw)
        except RuntimeError:
            pass

    def _output_callback(self, outdata: Any, frames: int, _time_info: Any, status: Any) -> None:
        """Audio thread callback filling speaker buffer and recording exact playback reference."""
        if status:
            logger.debug("Audio output status: %s", status)
        bytes_needed = frames * self.channels * 2  # int16 = 2 bytes per sample
        collected = bytearray()

        with self._playback_lock:
            if self._partial_chunk:
                take = min(len(self._partial_chunk), bytes_needed)
                collected.extend(self._partial_chunk[:take])
                self._partial_chunk = self._partial_chunk[take:]

            while len(collected) < bytes_needed and self._playback_chunks:
                chunk = self._playback_chunks.popleft()
                remaining = bytes_needed - len(collected)
                if len(chunk) <= remaining:
                    collected.extend(chunk)
                else:
                    collected.extend(chunk[:remaining])
                    self._partial_chunk = chunk[remaining:]

        if len(collected) < bytes_needed:
            collected.extend(b"\x00" * (bytes_needed - len(collected)))

        pcm_out = bytes(collected)
        self.dsp.push_playback_reference(pcm_out)
        if self._on_amplitude is not None:
            try:
                import numpy as np  # local fast reference
                samples = np.frombuffer(pcm_out, dtype=np.int16)
                if samples.size:
                    rms = float(np.sqrt(np.mean((samples.astype(np.float32) / 32768.0) ** 2)))
                    self._on_amplitude(min(1.0, rms * 4.5), "speaker")
            except Exception:
                pass
        outdata[:] = pcm_out

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        """Open and start input/output PCM audio streams using configured devices."""
        if self._running:
            return
        if self._backend is None:
            raise AudioDeviceError(
                "sounddevice is not installed. Install dependencies in .venv or use --text-only."
            )

        if hasattr(self._backend, "query_devices"):
            self.resolved_input_device = resolve_audio_device(
                self.input_device, kind="input", backend=self._backend
            )
            self.resolved_output_device = resolve_audio_device(
                self.output_device, kind="output", backend=self._backend
            )

        self._loop = loop
        self._input_queue = asyncio.Queue(maxsize=self.max_input_chunks)
        self.dsp.reset()
        self._running = True

        try:
            input_kwargs: dict[str, Any] = {
                "samplerate": self.input_sample_rate,
                "blocksize": self.chunk_frames,
                "channels": self.channels,
                "dtype": "int16",
                "callback": self._input_callback,
            }
            if self.resolved_input_device is not None:
                input_kwargs["device"] = self.resolved_input_device

            output_kwargs: dict[str, Any] = {
                "samplerate": self.output_sample_rate,
                "blocksize": 0,
                "channels": self.channels,
                "dtype": "int16",
                "callback": self._output_callback,
            }
            if self.resolved_output_device is not None:
                output_kwargs["device"] = self.resolved_output_device

            self._input_stream = self._backend.RawInputStream(**input_kwargs)
            self._output_stream = self._backend.RawOutputStream(**output_kwargs)
            self._input_stream.start()
            self._output_stream.start()
        except Exception as exc:
            self.stop()
            raise AudioDeviceError(
                f"Could not open Windows audio devices ({exc}). "
                "Check microphone permissions and playback device, or run with --text-only."
            ) from exc

    async def read_input_chunk(self, timeout: float = 0.2) -> bytes | None:
        """Read next raw mic PCM chunk, or None on timeout when idle/muted."""
        if self._input_queue is None:
            return None
        try:
            chunk = await asyncio.wait_for(self._input_queue.get(), timeout=timeout)
        except asyncio.TimeoutError:
            return None
        if self._muted:
            return None
        return chunk

    async def read_processed_chunk(self, timeout: float = 0.1) -> ProcessedAudioFrame | None:
        """Read next mic chunk and run AEC, noise suppression, and VAD."""
        raw = await self.read_input_chunk(timeout=timeout)
        if raw is None:
            return None
        return self.dsp.process_capture_chunk(raw)

    def stop(self) -> None:
        """Stop and release audio streams, reset DSP buffers, and clear queues."""
        self._running = False
        self.clear_playback()
        self.dsp.reset()

        if self._input_queue is not None:
            while not self._input_queue.empty():
                try:
                    self._input_queue.get_nowait()
                except asyncio.QueueEmpty:
                    break

        for stream_attr in ("_input_stream", "_output_stream"):
            stream = getattr(self, stream_attr, None)
            setattr(self, stream_attr, None)
            if stream is not None:
                try:
                    stream.stop()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
