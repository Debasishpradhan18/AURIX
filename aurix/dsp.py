"""Real-time DSP pipeline: 24->16 kHz playback reference, NLMS AEC, noise suppression, and VAD."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import math
import threading
import time
from typing import Any

import numpy as np

try:
    import webrtcvad
except ImportError:  # pragma: no cover - fallback when wheel is unavailable
    webrtcvad = None  # type: ignore[assignment]


_INT16_SCALE = 32768.0


def pcm16_to_float(pcm_bytes: bytes) -> np.ndarray:
    """Convert little-endian int16 PCM bytes to float32 in [-1.0, 1.0]."""
    if not pcm_bytes:
        return np.zeros(0, dtype=np.float32)
    samples = np.frombuffer(pcm_bytes, dtype="<i2").astype(np.float32)
    return samples / _INT16_SCALE


def float_to_pcm16(samples: np.ndarray) -> bytes:
    """Clip float samples in [-1.0, 1.0] and convert to little-endian int16 PCM bytes."""
    if samples.size == 0:
        return b""
    clipped = np.clip(samples * _INT16_SCALE, -32768.0, 32767.0)
    return np.rint(clipped).astype("<i2").tobytes()


class PlaybackReferenceBuffer:
    """Thread-safe far-end playback reference resampled from 24 kHz to 16 kHz."""

    def __init__(
        self,
        *,
        input_sample_rate: int = 16000,
        output_sample_rate: int = 24000,
        max_seconds: float = 2.0,
    ) -> None:
        self.input_sample_rate = input_sample_rate
        self.output_sample_rate = output_sample_rate
        self.max_samples = max(int(input_sample_rate * max_seconds), 3200)

        self._lock = threading.Lock()
        self._ring: deque[float] = deque(maxlen=self.max_samples)
        self._resample_tail = np.zeros(0, dtype=np.float32)
        self._prev_24k_sample: float = 0.0
        self._last_active_monotonic: float = 0.0
        self._total_samples_pushed: int = 0

    def push_playback_24k(self, pcm_bytes: bytes) -> None:
        """Record actual 24 kHz PCM bytes written to speaker output and resample to 16 kHz."""
        if not pcm_bytes:
            return
        samples_24k = pcm16_to_float(pcm_bytes)
        if samples_24k.size == 0:
            return

        rms = float(np.sqrt(np.mean(samples_24k * samples_24k)))
        now = time.monotonic()

        with self._lock:
            if rms > 5e-4:
                self._last_active_monotonic = now

            if self.output_sample_rate == self.input_sample_rate:
                resampled = samples_24k
            else:
                resampled = self._resample_locked(samples_24k)

            if resampled.size:
                self._ring.extend(resampled.tolist())
                self._total_samples_pushed += int(resampled.size)

    def _resample_locked(self, chunk: np.ndarray) -> np.ndarray:
        """Anti-aliased 3:2 rational resampling (24 kHz -> 16 kHz) or general linear fallback."""
        if self.output_sample_rate == 24000 and self.input_sample_rate == 16000:
            # 3-tap low-pass smoothing before 3:2 decimation/interpolation.
            combined = np.concatenate((self._resample_tail, chunk))
            usable = (combined.size // 3) * 3
            if usable == 0:
                self._resample_tail = combined
                return np.zeros(0, dtype=np.float32)

            block = combined[:usable]
            self._resample_tail = combined[usable:]

            padded = np.concatenate((np.array([self._prev_24k_sample], dtype=np.float32), block))
            self._prev_24k_sample = float(block[-1])
            # Simple anti-alias smoothing: 0.25*x[n-1] + 0.5*x[n] + 0.25*x[n+1]
            smoothed = np.empty_like(block)
            smoothed[:-1] = 0.25 * padded[:-2] + 0.5 * padded[1:-1] + 0.25 * padded[2:]
            smoothed[-1] = 0.25 * padded[-2] + 0.75 * padded[-1]

            triples = smoothed.reshape(-1, 3)
            out = np.empty(triples.shape[0] * 2, dtype=np.float32)
            out[0::2] = triples[:, 0]
            out[1::2] = 0.5 * (triples[:, 1] + triples[:, 2])
            return out

        ratio = self.input_sample_rate / float(self.output_sample_rate)
        out_len = max(1, int(round(chunk.size * ratio)))
        src_x = np.linspace(0.0, 1.0, num=chunk.size, endpoint=False)
        dst_x = np.linspace(0.0, 1.0, num=out_len, endpoint=False)
        return np.interp(dst_x, src_x, chunk).astype(np.float32)

    def get_recent(self, num_samples: int) -> np.ndarray:
        """Return up to the latest `num_samples` of 16 kHz far-end reference (left-padded with zeros)."""
        with self._lock:
            buf = np.fromiter(self._ring, dtype=np.float32)
        if buf.size >= num_samples:
            return buf[-num_samples:]
        out = np.zeros(num_samples, dtype=np.float32)
        if buf.size > 0:
            out[-buf.size :] = buf
        return out

    def has_recent_activity(self, hold_ms: int) -> bool:
        """Return True if non-silent speaker audio played within the last `hold_ms` ms."""
        with self._lock:
            last = self._last_active_monotonic
        if last <= 0.0:
            return False
        return (time.monotonic() - last) * 1000.0 <= float(hold_ms)

    def mark_silent(self) -> None:
        """Clear recent activity timestamp (e.g., on explicit playback clear/reset)."""
        with self._lock:
            self._last_active_monotonic = 0.0

    def reset(self) -> None:
        """Reset all reference history."""
        with self._lock:
            self._ring.clear()
            self._resample_tail = np.zeros(0, dtype=np.float32)
            self._prev_24k_sample = 0.0
            self._last_active_monotonic = 0.0
            self._total_samples_pushed = 0


@dataclass(slots=True)
class AECMetrics:
    """Diagnostics from a single AEC frame."""

    echo_active: bool
    double_talk: bool
    erle_db: float
    estimated_delay_samples: int


class AcousticEchoCanceller:
    """Delay-aligned Normalized LMS adaptive echo canceller with double-talk freeze."""

    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        filter_taps: int = 512,
        max_delay_ms: int = 250,
        step_size: float = 0.65,
        regularization: float = 1e-4,
    ) -> None:
        self.sample_rate = sample_rate
        self.filter_taps = max(64, int(filter_taps))
        self.max_delay_samples = max(0, int(sample_rate * max_delay_ms / 1000.0))
        self.step_size = step_size
        self.regularization = regularization

        self._weights = np.zeros(self.filter_taps, dtype=np.float32)
        self._delay_samples = 0
        self._erle_db = 0.0
        self._frames_with_echo = 0
        self._delay_recheck_counter = 0

    @property
    def erle_db(self) -> float:
        """Smoothed Echo Return Loss Enhancement in dB."""
        return self._erle_db

    @property
    def is_reliable(self) -> bool:
        """True once AEC has observed enough far-end echo frames and achieves >= 6 dB attenuation."""
        return self._frames_with_echo >= 8 and self._erle_db >= 6.0

    def reset(self) -> None:
        """Reset adaptive weights and delay estimate."""
        self._weights.fill(0.0)
        self._delay_samples = 0
        self._erle_db = 0.0
        self._frames_with_echo = 0
        self._delay_recheck_counter = 0

    def _estimate_bulk_delay(self, mic_frame: np.ndarray, ref_window: np.ndarray) -> tuple[int, float]:
        """Find bulk delay `d` in [0, max_delay_samples] maximizing normalized cross-correlation."""
        frame_len = mic_frame.size
        if self.max_delay_samples == 0 or ref_window.size < frame_len + self.max_delay_samples:
            return 0, 0.0

        # Search segment ends at ref_window[-1], so lag `d` compares mic_frame with
        # ref_window[-frame_len - d : -d or None].
        search_len = frame_len + self.max_delay_samples
        ref_seg = ref_window[-search_len:]

        mic_norm = float(np.linalg.norm(mic_frame))
        if mic_norm < 1e-5:
            return self._delay_samples, 0.0

        nfft = 1 << int(math.ceil(math.log2(ref_seg.size + frame_len)))
        # Cross-correlation via FFT: corr[k] = sum_n ref_seg[k + n] * mic_frame[n]
        ref_fft = np.fft.rfft(ref_seg, n=nfft)
        mic_fft = np.fft.rfft(mic_frame, n=nfft)
        corr = np.fft.irfft(ref_fft * np.conj(mic_fft), n=nfft)

        # Valid starting offsets k in [0, max_delay_samples] correspond to delay d = max_delay_samples - k
        valid_corr = np.abs(corr[: self.max_delay_samples + 1])

        # Compute local energy of each frame_len window in ref_seg via cumulative sum.
        sq = ref_seg.astype(np.float64) ** 2
        csum = np.concatenate((np.array([0.0]), np.cumsum(sq)))
        win_energies = csum[frame_len : frame_len + self.max_delay_samples + 1] - csum[: self.max_delay_samples + 1]
        win_norms = np.sqrt(np.maximum(win_energies, 1e-10))

        norm_corr = valid_corr / (mic_norm * win_norms)
        best_k = int(np.argmax(norm_corr))
        best_score = float(norm_corr[best_k])
        best_delay = self.max_delay_samples - best_k
        return best_delay, best_score

    def process(self, mic_frame: np.ndarray, ref_buffer: PlaybackReferenceBuffer) -> tuple[np.ndarray, AECMetrics]:
        """Cancel acoustic echo from `mic_frame` using `ref_buffer`."""
        frame_len = mic_frame.size
        if frame_len == 0:
            return mic_frame, AECMetrics(False, False, self._erle_db, self._delay_samples)

        needed = frame_len + self.filter_taps + self.max_delay_samples
        ref_window = ref_buffer.get_recent(needed)
        ref_rms = float(np.sqrt(np.mean(ref_window * ref_window))) if ref_window.size else 0.0

        if ref_rms < 5e-4:
            return mic_frame, AECMetrics(False, False, self._erle_db, self._delay_samples)

        self._delay_recheck_counter += 1
        if self._frames_with_echo < 5 or self._delay_recheck_counter >= 10:
            self._delay_recheck_counter = 0
            est_delay, corr_score = self._estimate_bulk_delay(mic_frame, ref_window)
            if corr_score > 0.28:
                # Leave a small 16-sample pre-cursor margin so the main reflection sits
                # comfortably inside the causal FIR filter window even under jitter.
                target_delay = max(0, est_delay - 16)
                if abs(target_delay - self._delay_samples) > 16 or self._frames_with_echo < 3:
                    self._delay_samples = target_delay

        delay = min(self._delay_samples, self.max_delay_samples)
        end_idx = ref_window.size - delay
        start_idx = end_idx - (frame_len + self.filter_taps - 1)
        if start_idx < 0:
            return mic_frame, AECMetrics(False, False, self._erle_db, delay)

        x_seg = ref_window[start_idx:end_idx]

        # Build sliding tap matrix using stride tricks: shape (frame_len, filter_taps)
        # Row i holds reversed reference window [x(i + taps - 1), ..., x(i)].
        windows = np.lib.stride_tricks.sliding_window_view(x_seg, self.filter_taps)[:, ::-1]

        # Forward prediction with current weights to evaluate double-talk before adapting.
        y_hat = windows @ self._weights
        e_pre = mic_frame - y_hat

        mic_power = float(np.mean(mic_frame * mic_frame))
        echo_power = float(np.mean(y_hat * y_hat))
        err_power = float(np.mean(e_pre * e_pre))

        # Double-talk detection: if mic contains substantial energy unexplained by echo
        # and coherence between mic and aligned far-end is low, freeze weight updates.
        mic_norm = float(np.linalg.norm(mic_frame))
        y_norm = float(np.linalg.norm(y_hat))
        coherence = (
            abs(float(np.dot(mic_frame, y_hat))) / (mic_norm * y_norm + 1e-8)
            if y_norm > 1e-5
            else 0.0
        )
        double_talk = (
            self._frames_with_echo >= 5
            and mic_power > 2.2 * max(echo_power, 1e-5)
            and coherence < 0.45
        )

        if not double_talk:
            # Sub-block NLMS update (8-sample blocks = 40 updates per 20 ms frame) for fast
            # convergence and low CPU cost in Python/NumPy.
            block_size = 8
            out_err = np.empty_like(mic_frame)
            w = self._weights.copy()
            for start in range(0, frame_len, block_size):
                end = min(start + block_size, frame_len)
                x_blk = windows[start:end]
                d_blk = mic_frame[start:end]
                y_blk = x_blk @ w
                e_blk = d_blk - y_blk
                out_err[start:end] = e_blk

                # Normalized gradient across the sub-block.
                norm_sq = float(np.sum(x_blk * x_blk)) / max(1, end - start) + self.regularization
                grad = (e_blk @ x_blk) / max(1, end - start)
                w += (self.step_size / norm_sq) * grad

            self._weights = np.clip(w, -4.0, 4.0)
            cleaned = out_err
            out_power = float(np.mean(cleaned * cleaned))
            if mic_power > 1e-6 and out_power > 1e-10:
                inst_erle = 10.0 * math.log10(mic_power / out_power)
                inst_erle = max(-5.0, min(35.0, inst_erle))
                if self._frames_with_echo == 0:
                    self._erle_db = inst_erle
                else:
                    self._erle_db = 0.80 * self._erle_db + 0.20 * inst_erle
                self._frames_with_echo += 1
        else:
            cleaned = e_pre if err_power < mic_power else mic_frame

        return cleaned.astype(np.float32), AECMetrics(
            echo_active=True,
            double_talk=double_talk,
            erle_db=self._erle_db,
            estimated_delay_samples=delay,
        )


class NoiseSuppressor:
    """High-pass filter + adaptive spectral noise floor suppression for 16 kHz speech."""

    def __init__(self, *, sample_rate: int = 16000, enabled: bool = True) -> None:
        self.sample_rate = sample_rate
        self.enabled = enabled
        self._hp_prev_x = 0.0
        self._hp_prev_y = 0.0
        # ~80 Hz first-order high-pass coefficient.
        rc = 1.0 / (2.0 * math.pi * 80.0)
        dt = 1.0 / float(sample_rate)
        self._hp_alpha = rc / (rc + dt)
        self._noise_psd: np.ndarray | None = None
        self._gain_floor = 0.18

    def reset(self) -> None:
        """Reset filter memory and noise floor estimate."""
        self._hp_prev_x = 0.0
        self._hp_prev_y = 0.0
        self._noise_psd = None

    def process(self, frame: np.ndarray, *, update_noise_floor: bool = True) -> np.ndarray:
        """Apply DC/rumble high-pass filtering and gentle Wiener spectral suppression."""
        if not self.enabled or frame.size == 0:
            return frame

        # First-order high-pass to eliminate DC offset and low-frequency fan/desk rumble.
        hp = np.empty_like(frame)
        alpha = self._hp_alpha
        prev_x = self._hp_prev_x
        prev_y = self._hp_prev_y
        for idx in range(frame.size):
            cur_x = float(frame[idx])
            cur_y = alpha * (prev_y + cur_x - prev_x)
            hp[idx] = cur_y
            prev_x = cur_x
            prev_y = cur_y
        self._hp_prev_x = prev_x
        self._hp_prev_y = prev_y

        spec = np.fft.rfft(hp)
        mag_sq = (spec.real * spec.real + spec.imag * spec.imag).astype(np.float32)

        if self._noise_psd is None or self._noise_psd.shape != mag_sq.shape:
            self._noise_psd = mag_sq.copy()
        elif update_noise_floor:
            # Minimum-tracking noise PSD update: fast decay downward, slow drift upward.
            down_mask = mag_sq < self._noise_psd
            self._noise_psd = np.where(
                down_mask,
                0.75 * self._noise_psd + 0.25 * mag_sq,
                0.985 * self._noise_psd + 0.015 * mag_sq,
            )

        assert self._noise_psd is not None
        # Wiener gain: max(floor, 1 - over_sub * noise_psd / (mag_sq + eps))
        gain = 1.0 - (1.25 * self._noise_psd) / (mag_sq + 1e-8)
        gain = np.clip(gain, self._gain_floor, 1.0)
        # Smooth gain across adjacent frequency bins to suppress musical noise.
        if gain.size >= 3:
            smoothed = gain.copy()
            smoothed[1:-1] = 0.2 * gain[:-2] + 0.6 * gain[1:-1] + 0.2 * gain[2:]
            gain = smoothed

        enhanced = np.fft.irfft(spec * gain, n=hp.size).astype(np.float32)
        return enhanced


class VoiceActivityDetector:
    """WebRTC VAD (20 ms frames) with hangover smoothing and fallback spectral check."""

    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        aggressiveness: int = 2,
        hangover_frames: int = 8,
    ) -> None:
        self.sample_rate = sample_rate
        self.aggressiveness = max(0, min(3, int(aggressiveness)))
        self.hangover_frames = max(0, int(hangover_frames))
        self._hangover_remaining = 0
        self._vad = webrtcvad.Vad(self.aggressiveness) if webrtcvad is not None else None

    @property
    def uses_webrtcvad(self) -> bool:
        """True if native WebRTC VAD is active."""
        return self._vad is not None

    def reset(self) -> None:
        """Reset hangover state."""
        self._hangover_remaining = 0

    def is_speech(self, pcm_bytes_16k: bytes, *, allow_hangover: bool = True) -> tuple[bool, bool]:
        """Return (speech_with_hangover, raw_frame_speech) for 20 ms 16 kHz mono PCM."""
        raw_speech = False
        expected_bytes = (self.sample_rate // 50) * 2  # 20 ms = 640 bytes at 16 kHz
        if self._vad is not None and len(pcm_bytes_16k) == expected_bytes:
            try:
                raw_speech = bool(self._vad.is_speech(pcm_bytes_16k, self.sample_rate))
            except Exception:
                raw_speech = False
        else:
            # Spectral speech-band energy ratio fallback (300–3400 Hz) if frame size or wheel differs.
            samples = pcm16_to_float(pcm_bytes_16k)
            if samples.size >= 32:
                spec = np.abs(np.fft.rfft(samples)) ** 2
                freqs = np.fft.rfftfreq(samples.size, d=1.0 / self.sample_rate)
                speech_band = float(np.sum(spec[(freqs >= 300.0) & (freqs <= 3400.0)]))
                total = float(np.sum(spec)) + 1e-9
                rms = float(np.sqrt(np.mean(samples * samples)))
                raw_speech = rms > 0.012 and (speech_band / total) > 0.55

        if raw_speech:
            self._hangover_remaining = self.hangover_frames
            return True, True

        if allow_hangover and self._hangover_remaining > 0:
            self._hangover_remaining -= 1
            return True, False

        return False, False


@dataclass(slots=True)
class ProcessedAudioFrame:
    """Output of the capture DSP pipeline."""

    pcm_bytes: bytes
    speech_detected: bool
    raw_speech: bool
    echo_active: bool
    double_talk: bool
    erle_db: float
    aec_reliable: bool


class AudioProcessorPipeline:
    """Combines speaker reference tracking, NLMS AEC, noise suppression, and WebRTC VAD."""

    def __init__(
        self,
        *,
        input_sample_rate: int = 16000,
        output_sample_rate: int = 24000,
        vad_aggressiveness: int = 2,
        aec_filter_taps: int = 512,
        aec_max_delay_ms: int = 250,
        noise_suppression: bool = True,
    ) -> None:
        self.reference = PlaybackReferenceBuffer(
            input_sample_rate=input_sample_rate,
            output_sample_rate=output_sample_rate,
        )
        self.aec = AcousticEchoCanceller(
            sample_rate=input_sample_rate,
            filter_taps=aec_filter_taps,
            max_delay_ms=aec_max_delay_ms,
        )
        self.noise_suppressor = NoiseSuppressor(
            sample_rate=input_sample_rate,
            enabled=noise_suppression,
        )
        self.vad = VoiceActivityDetector(
            sample_rate=input_sample_rate,
            aggressiveness=vad_aggressiveness,
        )

    def push_playback_reference(self, speaker_pcm_24k: bytes) -> None:
        """Feed speaker playback PCM bytes into the far-end reference buffer."""
        self.reference.push_playback_24k(speaker_pcm_24k)

    def process_capture_chunk(self, mic_pcm_16k: bytes) -> ProcessedAudioFrame:
        """Run AEC -> Noise Suppression -> VAD on one 20 ms 16 kHz mic PCM frame."""
        mic_float = pcm16_to_float(mic_pcm_16k)
        echo_cancelled, metrics = self.aec.process(mic_float, self.reference)

        # Only update the stationary noise estimate when neither echo nor double-talk is active.
        update_noise = not metrics.echo_active and not metrics.double_talk
        denoised = self.noise_suppressor.process(echo_cancelled, update_noise_floor=update_noise)
        cleaned_pcm = float_to_pcm16(denoised)

        # During active far-end echo, disable hangover so trailing echo tails don't stay open,
        # and require either double-talk confirmation or non-echo speech.
        speech, raw_speech = self.vad.is_speech(
            cleaned_pcm,
            allow_hangover=not metrics.echo_active,
        )
        if metrics.echo_active and not metrics.double_talk and not self.aec.is_reliable:
            speech = False

        return ProcessedAudioFrame(
            pcm_bytes=cleaned_pcm,
            speech_detected=speech,
            raw_speech=raw_speech,
            echo_active=metrics.echo_active,
            double_talk=metrics.double_talk,
            erle_db=metrics.erle_db,
            aec_reliable=self.aec.is_reliable,
        )

    def reset(self) -> None:
        """Reset all DSP buffers and adaptive state."""
        self.reference.reset()
        self.aec.reset()
        self.noise_suppressor.reset()
        self.vad.reset()
