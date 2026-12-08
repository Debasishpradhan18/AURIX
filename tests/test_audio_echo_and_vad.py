"""Regression tests for AEC, VAD, noise suppression, device selection, states, and duplexing."""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np

from aurix.actions import ActionExecutor
from aurix.audio import (
    AudioDeviceError,
    AudioIO,
    AudioState,
    list_audio_devices,
    resolve_audio_device,
)
from aurix.config import AurixConfig
from aurix.controller import TaskController
from aurix.dsp import (
    AudioProcessorPipeline,
    NoiseSuppressor,
    VoiceActivityDetector,
    float_to_pcm16,
    pcm16_to_float,
)
from aurix.live import LiveEvent, LiveSessionManager


def _voiced_speech_float(num_samples: int, sample_rate: int, *, f0: float = 145.0, amp: float = 0.25) -> np.ndarray:
    """Synthesize a rich multi-harmonic speech-like waveform for deterministic DSP/VAD tests."""
    t = np.arange(num_samples, dtype=np.float32) / float(sample_rate)
    sig = (
        0.50 * np.sin(2.0 * math.pi * f0 * t)
        + 0.30 * np.sin(2.0 * math.pi * (2.0 * f0) * t + 0.4)
        + 0.20 * np.sin(2.0 * math.pi * (3.0 * f0) * t + 0.9)
        + 0.12 * np.sin(2.0 * math.pi * (5.0 * f0) * t + 1.3)
    )
    # Slow syllabic amplitude modulation (~4 Hz) so VAD treats it as natural speech.
    env = 0.6 + 0.4 * np.sin(2.0 * math.pi * 4.0 * t)
    return (amp * env * sig).astype(np.float32)


class _DeviceQueryBackend:
    def query_hostapis(self) -> list[dict[str, object]]:
        return [
            {"name": "MME"},
            {"name": "Windows WASAPI"},
        ]

    def query_devices(self) -> list[dict[str, object]]:
        return [
            {"name": "Microphone Array", "hostapi": 0, "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 48000},
            {"name": "Speakers (Realtek)", "hostapi": 0, "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 48000},
            {"name": "Microphone Array", "hostapi": 1, "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 48000},
            {"name": "Headset (USB)", "hostapi": 1, "max_input_channels": 1, "max_output_channels": 2, "default_samplerate": 48000},
        ]


class _FakeStream:
    def __init__(self, **_kwargs: object) -> None:
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self) -> None:
        self.started = True

    def stop(self) -> None:
        self.stopped = True

    def close(self) -> None:
        self.closed = True


class _DuplexFakeAudioBackend(_DeviceQueryBackend):
    def __init__(self) -> None:
        self.streams: list[_FakeStream] = []

    def RawInputStream(self, **_kwargs: object) -> _FakeStream:
        s = _FakeStream()
        self.streams.append(s)
        return s

    def RawOutputStream(self, **_kwargs: object) -> _FakeStream:
        s = _FakeStream()
        self.streams.append(s)
        return s


class _MultiTurnSession:
    def __init__(self, turns: list[list[object]]) -> None:
        self._turns = list(turns)
        self.sent_realtime: list[dict[str, object]] = []
        self.tool_responses: list[object] = []

    async def send_realtime_input(self, **kwargs: object) -> None:
        self.sent_realtime.append(kwargs)

    async def send_tool_response(self, *, function_responses: object) -> None:
        self.tool_responses.append(function_responses)

    async def receive(self):
        if not self._turns:
            await asyncio.Event().wait()
            return
        for msg in self._turns.pop(0):
            await asyncio.sleep(0.01)
            yield msg


class _FakeClient:
    def __init__(self, session: _MultiTurnSession) -> None:
        class _ConnectCM:
            async def __aenter__(self_cm) -> _MultiTurnSession:
                return session

            async def __aexit__(self_cm, *_args: object) -> None:
                return None

        class _Live:
            def connect(self_live, **_kwargs: object) -> _ConnectCM:
                return _ConnectCM()

        class _Aio:
            live = _Live()

        self.aio = _Aio()


class TestAudioDSPAndEchoControl(unittest.IsolatedAsyncioTestCase):
    """Regression suite for AEC, VAD, NS, device selection, and half/full-duplex modes."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name) / "workspace"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_aec_cancels_delayed_speaker_echo_with_24k_reference(self) -> None:
        pipeline = AudioProcessorPipeline(
            input_sample_rate=16000,
            output_sample_rate=24000,
            aec_filter_taps=256,
            aec_max_delay_ms=150,
            noise_suppression=False,
        )

        # Simulate 40 frames (800 ms) of speaker speech at 24 kHz coupled into mic with
        # 40 ms acoustic delay (640 samples at 16 kHz) and multi-tap room reflection.
        rng = np.random.default_rng(42)
        total_24k = 40 * 480  # 480 samples = 20 ms at 24 kHz
        far_24k = (0.35 * rng.standard_normal(total_24k)).astype(np.float32)

        # Build simulated mic echo at 16 kHz by resampling reference first, then applying delay+RIR.
        echo_history = np.zeros(2000, dtype=np.float32)
        erle_values: list[float] = []
        raw_echo_powers: list[float] = []
        cancelled_powers: list[float] = []

        delay_16k = 400  # 25 ms hardware/room propagation delay
        rir = np.array([0.45, -0.18, 0.08], dtype=np.float32)

        for idx in range(40):
            spk_chunk_24k = float_to_pcm16(far_24k[idx * 480 : (idx + 1) * 480])
            pipeline.push_playback_reference(spk_chunk_24k)

            # Pull exact latest 320+delay+rir samples from reference to synthesize mic echo.
            ref_latest = pipeline.reference.get_recent(320 + delay_16k + 10)
            delayed = ref_latest[-(320 + delay_16k + 2) : -(delay_16k - 1) if delay_16k > 1 else None]
            mic_echo = (
                rir[0] * delayed[2 : 2 + 320]
                + rir[1] * delayed[1 : 1 + 320]
                + rir[2] * delayed[0 : 320]
            ).astype(np.float32)

            processed = pipeline.process_capture_chunk(float_to_pcm16(mic_echo))
            out_float = pcm16_to_float(processed.pcm_bytes)

            if idx >= 15:
                erle_values.append(processed.erle_db)
                raw_echo_powers.append(float(np.mean(mic_echo * mic_echo)))
                cancelled_powers.append(float(np.mean(out_float * out_float)))

        mean_erle = sum(erle_values) / len(erle_values)
        self.assertGreater(mean_erle, 8.0, f"Expected >8 dB echo attenuation, got {mean_erle:.2f} dB")
        self.assertTrue(pipeline.aec.is_reliable)
        self.assertLess(sum(cancelled_powers), 0.20 * sum(raw_echo_powers))
        _ = echo_history

    def test_aec_preserves_near_end_speech_during_double_talk(self) -> None:
        pipeline = AudioProcessorPipeline(
            input_sample_rate=16000,
            output_sample_rate=24000,
            aec_filter_taps=256,
            aec_max_delay_ms=120,
            noise_suppression=True,
        )
        rng = np.random.default_rng(7)
        delay_16k = 320

        # Train AEC for 25 frames on pure far-end speaker audio.
        for _ in range(25):
            spk_24k = (0.30 * rng.standard_normal(480)).astype(np.float32)
            pipeline.push_playback_reference(float_to_pcm16(spk_24k))
            ref_seg = pipeline.reference.get_recent(320 + delay_16k)
            mic_echo = 0.40 * ref_seg[:320]
            pipeline.process_capture_chunk(float_to_pcm16(mic_echo))

        # Now inject simultaneous user voiced speech (double-talk) over the echo.
        near_speech = _voiced_speech_float(320 * 10, 16000, amp=0.40)
        detected_any = False
        double_talk_seen = False
        for i in range(10):
            spk_24k = (0.20 * rng.standard_normal(480)).astype(np.float32)
            pipeline.push_playback_reference(float_to_pcm16(spk_24k))
            ref_seg = pipeline.reference.get_recent(320 + delay_16k)
            mic_mix = 0.35 * ref_seg[:320] + near_speech[i * 320 : (i + 1) * 320]
            res = pipeline.process_capture_chunk(float_to_pcm16(mic_mix))
            if res.double_talk:
                double_talk_seen = True
            if res.speech_detected:
                detected_any = True

        self.assertTrue(double_talk_seen, "Double-talk detector should freeze adaptation during barge-in")
        self.assertTrue(detected_any, "User speech during playback should be detected by VAD")

    def test_noise_suppressor_and_webrtcvad(self) -> None:
        ns = NoiseSuppressor(sample_rate=16000, enabled=True)
        rng = np.random.default_rng(123)
        # Feed 15 frames of stationary fan noise + DC offset so noise PSD is estimated.
        noisy_rms_list: list[float] = []
        clean_rms_list: list[float] = []
        for idx in range(15):
            noise = (0.04 * rng.standard_normal(320) + 0.03).astype(np.float32)
            out = ns.process(noise, update_noise_floor=True)
            if idx >= 5:
                noisy_rms_list.append(float(np.sqrt(np.mean(noise * noise))))
                clean_rms_list.append(float(np.sqrt(np.mean(out * out))))

        self.assertLess(sum(clean_rms_list), 0.55 * sum(noisy_rms_list))

        vad = VoiceActivityDetector(sample_rate=16000, aggressiveness=2, hangover_frames=2)
        self.assertTrue(vad.uses_webrtcvad)

        silence_speech, silence_raw = vad.is_speech(b"\x00" * 640)
        self.assertFalse(silence_speech)
        self.assertFalse(silence_raw)

        voiced = _voiced_speech_float(320 * 5, 16000, f0=150.0, amp=0.35)
        voiced_hits = [vad.is_speech(float_to_pcm16(voiced[i * 320 : (i + 1) * 320]))[1] for i in range(5)]
        self.assertTrue(any(voiced_hits))

    def test_device_resolution_by_index_name_and_errors(self) -> None:
        backend = _DeviceQueryBackend()
        devices = list_audio_devices(backend=backend)
        self.assertEqual(len(devices), 4)

        # Substring match should prefer Windows WASAPI over MME.
        self.assertEqual(resolve_audio_device("Microphone Array", kind="input", backend=backend), 2)
        self.assertEqual(resolve_audio_device("Headset", kind="output", backend=backend), 3)
        self.assertEqual(resolve_audio_device("1", kind="output", backend=backend), 1)
        self.assertIsNone(resolve_audio_device("", kind="input", backend=backend))

        with self.assertRaises(AudioDeviceError):
            resolve_audio_device("Speakers", kind="input", backend=backend)
        with self.assertRaises(AudioDeviceError):
            resolve_audio_device("Nonexistent", kind="output", backend=backend)

    async def test_half_duplex_gates_mic_during_playback_and_resumes(self) -> None:
        config = AurixConfig(
            api_key="AIzaFakeKey12345",
            workspace_dir=self.workspace,
            duplex_mode="half_duplex",
            speech_hold_ms=80,
        )
        controller = TaskController(ActionExecutor(self.workspace))
        audio = AudioIO(
            duplex_mode="half_duplex",
            speech_hold_ms=80,
            backend=_DuplexFakeAudioBackend(),
        )

        speech_turn = [
            SimpleNamespace(
                setup_complete=True,
                go_away=None,
                tool_call=None,
                tool_call_cancellation=None,
                server_content=SimpleNamespace(
                    interrupted=False,
                    input_transcription=None,
                    output_transcription=None,
                    model_turn=SimpleNamespace(
                        parts=[
                            SimpleNamespace(
                                inline_data=SimpleNamespace(
                                    data=float_to_pcm16(_voiced_speech_float(480 * 4, 24000, amp=0.3))
                                ),
                                text=None,
                                function_call=None,
                            )
                        ]
                    ),
                    turn_complete=True,
                ),
            )
        ]
        session = _MultiTurnSession([speech_turn])
        events: list[LiveEvent] = []
        manager = LiveSessionManager(
            config,
            controller,
            audio=audio,
            client_factory=lambda _cfg: _FakeClient(session),
            on_event=events.append,
        )

        async def _drive() -> None:
            try:
                await asyncio.sleep(0.06)
                # Drain one speaker output block so reference activity is recorded.
                outbuf = bytearray(960)
                audio._output_callback(outbuf, 480, None, None)

                # While AURIX is speaking in half-duplex mode, feed loud echo into mic.
                echo_pcm = float_to_pcm16(_voiced_speech_float(320, 16000, amp=0.4))
                for _ in range(4):
                    audio._input_callback(echo_pcm, 320, None, None)
                    await asyncio.sleep(0.02)

                self.assertEqual(manager.audio_state, AudioState.SPEAKING)
                sent_audio_while_speaking = [c for c in session.sent_realtime if "audio" in c]
                self.assertEqual(len(sent_audio_while_speaking), 0)

                # Drain remaining playback and wait past speech_hold_ms (80 ms).
                audio.clear_playback()
                await asyncio.sleep(0.14)

                # Now feed real user speech; AURIX should be LISTENING and transmit speech.
                continuous_speech = _voiced_speech_float(320 * 4, 16000, f0=165.0, amp=0.4)
                for idx in range(4):
                    user_pcm = float_to_pcm16(continuous_speech[idx * 320 : (idx + 1) * 320])
                    audio._input_callback(user_pcm, 320, None, None)
                    await asyncio.sleep(0.025)

                await asyncio.sleep(0.05)
            finally:
                manager.request_shutdown()

        driver = asyncio.create_task(_drive())
        exit_code = await manager.run()
        await driver

        self.assertEqual(exit_code, 0)
        sent_audio_after_playback = [c for c in session.sent_realtime if "audio" in c]
        self.assertGreater(len(sent_audio_after_playback), 0)
        self.assertFalse(any("interrupted" in e.message.lower() for e in events))

    async def test_full_duplex_suppresses_echo_and_allows_user_barge_in(self) -> None:
        config = AurixConfig(
            api_key="AIzaFakeKey12345",
            workspace_dir=self.workspace,
            duplex_mode="full_duplex",
            speech_hold_ms=120,
        )
        controller = TaskController(ActionExecutor(self.workspace))
        audio = AudioIO(
            duplex_mode="full_duplex",
            speech_hold_ms=120,
            aec_filter_taps=128,
            aec_max_delay_ms=80,
            backend=_DuplexFakeAudioBackend(),
        )

        # Long speaker turn buffered locally so playback stays active.
        long_audio = float_to_pcm16(_voiced_speech_float(480 * 20, 24000, amp=0.2))
        ai_turn = [
            SimpleNamespace(
                setup_complete=True,
                go_away=None,
                tool_call=None,
                tool_call_cancellation=None,
                server_content=SimpleNamespace(
                    interrupted=False,
                    input_transcription=None,
                    output_transcription=None,
                    model_turn=SimpleNamespace(
                        parts=[
                            SimpleNamespace(
                                inline_data=SimpleNamespace(data=long_audio),
                                text=None,
                                function_call=None,
                            )
                        ]
                    ),
                    turn_complete=False,
                ),
            )
        ]
        session = _MultiTurnSession([ai_turn])
        events: list[LiveEvent] = []
        manager = LiveSessionManager(
            config,
            controller,
            audio=audio,
            client_factory=lambda _cfg: _FakeClient(session),
            on_event=events.append,
        )

        async def _drive() -> None:
            try:
                for _ in range(30):
                    if manager.audio_state == AudioState.SPEAKING:
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(manager.audio_state, AudioState.SPEAKING)

                # Simulate silent/suppressed room frames while speaker plays -> no barge-in!
                for _ in range(4):
                    audio._input_callback(b"\x00" * 640, 320, None, None)
                    await asyncio.sleep(0.02)
                self.assertEqual(manager.audio_state, AudioState.SPEAKING)
                self.assertEqual(len([c for c in session.sent_realtime if "audio" in c]), 0)

                # Now user speaks directly over AURIX (natural barge-in >= 2 speech frames).
                barge_speech = _voiced_speech_float(320 * 5, 16000, f0=155.0, amp=0.45)
                for idx in range(5):
                    barge_pcm = float_to_pcm16(barge_speech[idx * 320 : (idx + 1) * 320])
                    audio._input_callback(barge_pcm, 320, None, None)
                    await asyncio.sleep(0.025)

                await asyncio.sleep(0.06)
                self.assertEqual(audio.playback_chunk_count, 0)
                state_history = [e.message for e in events if e.kind == "audio_state"]
                self.assertIn(AudioState.INTERRUPTED.value, state_history)
                self.assertGreater(len([c for c in session.sent_realtime if "audio" in c]), 0)
            finally:
                manager.request_shutdown()

        driver = asyncio.create_task(_drive())
        exit_code = await manager.run()
        await driver

        self.assertEqual(exit_code, 0)
        self.assertTrue(any("interrupted aurix playback" in e.message.lower() for e in events))

    async def test_continuous_multi_turn_and_clean_state_lifecycle(self) -> None:
        config = AurixConfig(
            api_key="AIzaFakeKey12345",
            workspace_dir=self.workspace,
            duplex_mode="half_duplex",
            speech_hold_ms=50,
        )
        controller = TaskController(ActionExecutor(self.workspace))
        audio = AudioIO(
            duplex_mode="half_duplex",
            speech_hold_ms=50,
            backend=_DuplexFakeAudioBackend(),
        )

        turn1 = [
            SimpleNamespace(
                setup_complete=True,
                go_away=None,
                tool_call=None,
                tool_call_cancellation=None,
                server_content=SimpleNamespace(
                    interrupted=False,
                    input_transcription=None,
                    output_transcription=None,
                    model_turn=SimpleNamespace(
                        parts=[SimpleNamespace(inline_data=None, text="First reply. ", function_call=None)]
                    ),
                    turn_complete=True,
                ),
            )
        ]
        turn2 = [
            SimpleNamespace(
                setup_complete=None,
                go_away=None,
                tool_call=None,
                tool_call_cancellation=None,
                server_content=SimpleNamespace(
                    interrupted=False,
                    input_transcription=None,
                    output_transcription=None,
                    model_turn=SimpleNamespace(
                        parts=[SimpleNamespace(inline_data=None, text="Second reply.", function_call=None)]
                    ),
                    turn_complete=True,
                ),
            )
        ]

        session = _MultiTurnSession([turn1, turn2])
        seen_states: list[str] = []
        texts: list[str] = []

        def _on_event(ev: LiveEvent) -> None:
            if ev.kind == "audio_state":
                seen_states.append(ev.message)
            elif ev.kind == "assistant_text":
                texts.append(ev.message)

        manager = LiveSessionManager(
            config,
            controller,
            audio=audio,
            client_factory=lambda _cfg: _FakeClient(session),
            on_event=_on_event,
        )

        async def _drive() -> None:
            try:
                await asyncio.sleep(0.08)
                await manager.send_text("Turn two follow-up")
                await asyncio.sleep(0.06)
                manager.mute()
                self.assertEqual(manager.audio_state, AudioState.MUTED)
                manager.unmute()
                self.assertEqual(manager.audio_state, AudioState.LISTENING)
            finally:
                manager.request_shutdown()

        driver = asyncio.create_task(_drive())
        exit_code = await manager.run()
        await driver

        self.assertEqual(exit_code, 0)
        self.assertEqual("".join(texts), "First reply. Second reply.")
        self.assertIn("LISTENING", seen_states)
        self.assertIn("THINKING", seen_states)
        self.assertIn("MUTED", seen_states)
        self.assertEqual(manager.audio_state, AudioState.IDLE)
        self.assertFalse(audio.is_running)


if __name__ == "__main__":
    unittest.main()
