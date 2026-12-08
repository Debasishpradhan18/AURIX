"""Offline unit tests for AudioIO, configuration, privacy redaction, and LiveSessionManager."""

from __future__ import annotations

import asyncio
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from aurix.actions import ActionExecutor
from aurix.audio import AudioDeviceError, AudioIO
from aurix.config import AurixConfig
from aurix.controller import TaskController
from aurix.live import LiveEvent, LiveSessionManager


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


class _FakeSoundDevice:
    def __init__(self, *, fail_open: bool = False) -> None:
        self.fail_open = fail_open
        self.streams: list[_FakeStream] = []

    def RawInputStream(self, **kwargs: object) -> _FakeStream:
        if self.fail_open:
            raise OSError("No microphone available")
        stream = _FakeStream(**kwargs)
        self.streams.append(stream)
        return stream

    def RawOutputStream(self, **kwargs: object) -> _FakeStream:
        if self.fail_open:
            raise OSError("No speaker available")
        stream = _FakeStream(**kwargs)
        self.streams.append(stream)
        return stream


class _FakeSession:
    def __init__(self, incoming_turns: list[list[object]]) -> None:
        self._turns = list(incoming_turns)
        self.sent_realtime: list[dict[str, object]] = []
        self.tool_responses: list[object] = []

    async def send_realtime_input(self, **kwargs: object) -> None:
        self.sent_realtime.append(kwargs)

    async def send_tool_response(self, *, function_responses: object) -> None:
        self.tool_responses.append(function_responses)

    async def receive(self):
        if not self._turns:
            await asyncio.sleep(0.05)
            return
        turn = self._turns.pop(0)
        for msg in turn:
            await asyncio.sleep(0.01)
            yield msg


class _FakeConnectCM:
    def __init__(self, session: _FakeSession) -> None:
        self._session = session

    async def __aenter__(self) -> _FakeSession:
        return self._session

    async def __aexit__(self, *_args: object) -> None:
        return None


class _FakeClient:
    def __init__(self, session: _FakeSession | None = None, *, error: Exception | None = None) -> None:
        self._session = session
        self._error = error

        class _Live:
            def __init__(self, outer: _FakeClient) -> None:
                self._outer = outer

            def connect(self, **_kwargs: object) -> _FakeConnectCM:
                if self._outer._error is not None:
                    raise self._outer._error
                assert self._outer._session is not None
                return _FakeConnectCM(self._outer._session)

        class _Aio:
            def __init__(self, outer: _FakeClient) -> None:
                self.live = _Live(outer)

        self.aio = _Aio(self)


class TestAudioConfigAndLive(unittest.IsolatedAsyncioTestCase):
    """Tests for audio bounds, mute privacy, Live tool dispatch, interruption, and errors."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp_dir.name) / "workspace"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_config_validation_and_secret_redaction(self) -> None:
        missing = AurixConfig(api_key="", workspace_dir=self.workspace)
        self.assertTrue(missing.validate_for_live())
        self.assertFalse(missing.safe_summary()["api_key_configured"])

        placeholder = AurixConfig(api_key="your_gemini_api_key_here", workspace_dir=self.workspace)
        self.assertTrue(placeholder.validate_for_live())

        configured = AurixConfig(api_key="AIzaFakeSecret123456", workspace_dir=self.workspace)
        self.assertEqual(configured.validate_for_live(), [])
        summary_str = str(configured.safe_summary())
        self.assertNotIn("AIzaFakeSecret123456", summary_str)

    async def test_audio_bounded_buffer_mute_clear_and_device_error(self) -> None:
        backend = _FakeSoundDevice()
        audio = AudioIO(max_input_chunks=4, max_playback_chunks=3, backend=backend)
        audio.start(asyncio.get_running_loop())

        for idx in range(6):
            audio.enqueue_playback(bytes([idx + 1]) * 8)
        self.assertEqual(audio.playback_chunk_count, 3)

        dropped = audio.clear_playback()
        self.assertEqual(dropped, 3)
        self.assertEqual(audio.playback_chunk_count, 0)

        outbuf = bytearray(8)
        audio._output_callback(outbuf, 4, None, None)
        self.assertEqual(bytes(outbuf), b"\x00" * 8)

        # Muted audio must never enter the input queue.
        audio.set_muted(True)
        audio._input_callback(b"\x01\x02\x03\x04", 2, None, None)
        await asyncio.sleep(0.02)
        self.assertIsNone(await audio.read_input_chunk(timeout=0.05))

        audio.stop()
        self.assertTrue(all(s.stopped and s.closed for s in backend.streams))

        failing = AudioIO(backend=_FakeSoundDevice(fail_open=True))
        with self.assertRaises(AudioDeviceError):
            failing.start(asyncio.get_running_loop())

    async def test_live_tool_call_interruption_and_clean_shutdown(self) -> None:
        config = AurixConfig(api_key="AIzaFakeSecret123456", workspace_dir=self.workspace)
        executor = ActionExecutor(self.workspace)
        controller = TaskController(executor)
        backend = _FakeSoundDevice()
        audio = AudioIO(backend=backend)

        tool_msg = SimpleNamespace(
            setup_complete=True,
            go_away=None,
            tool_call=SimpleNamespace(
                function_calls=[
                    SimpleNamespace(
                        id="call-note-1",
                        name="create_note",
                        args={"title": "Voice Note", "content": "Hello from AURIX"},
                    )
                ]
            ),
            tool_call_cancellation=None,
            server_content=None,
        )
        audio_msg = SimpleNamespace(
            setup_complete=None,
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
                            inline_data=SimpleNamespace(data=b"\x10\x20" * 10),
                            text="Created your note.",
                            function_call=None,
                        )
                    ]
                ),
                turn_complete=False,
            ),
        )
        interrupt_msg = SimpleNamespace(
            setup_complete=None,
            go_away=None,
            tool_call=None,
            tool_call_cancellation=None,
            server_content=SimpleNamespace(
                interrupted=True,
                input_transcription=None,
                output_transcription=None,
                model_turn=None,
                turn_complete=True,
            ),
        )

        fake_session = _FakeSession([[tool_msg, audio_msg, interrupt_msg]])
        events: list[LiveEvent] = []
        manager = LiveSessionManager(
            config,
            controller,
            audio=audio,
            client_factory=lambda _cfg: _FakeClient(fake_session),
            on_event=events.append,
        )

        # Run a single session; stop shortly after messages are processed.
        async def _stop_soon() -> None:
            await asyncio.sleep(0.15)
            manager.request_shutdown()

        stopper = asyncio.create_task(_stop_soon())
        exit_code = await manager.run()
        await stopper

        self.assertEqual(exit_code, 0)
        self.assertEqual(len(fake_session.tool_responses), 1)
        note_file = self.workspace / "Voice Note.txt"
        self.assertTrue(note_file.exists())
        self.assertEqual(note_file.read_text(encoding="utf-8"), "Hello from AURIX")
        # Interruption + shutdown cleared playback buffer.
        self.assertEqual(audio.playback_chunk_count, 0)
        self.assertTrue(any("interrupted" in e.message.lower() for e in events))

    async def test_live_api_error_redacts_secret_and_fails_cleanly(self) -> None:
        secret = "AIzaVerySecretKeyValue987"
        config = AurixConfig(api_key=secret, workspace_dir=self.workspace, max_reconnect_attempts=1)
        controller = TaskController(ActionExecutor(self.workspace))
        events: list[LiveEvent] = []

        manager = LiveSessionManager(
            config,
            controller,
            text_only=True,
            client_factory=lambda _cfg: _FakeClient(
                error=RuntimeError(f"401 Unauthorized for api_key={secret}")
            ),
            on_event=events.append,
        )

        exit_code = await manager.run()
        self.assertEqual(exit_code, 1)
        combined = "\n".join(e.message for e in events)
        self.assertIn("[REDACTED]", combined)
        self.assertNotIn(secret, combined)

    async def test_live_mute_blocks_audio_upload_and_emergency_stop_clears_playback(self) -> None:
        config = AurixConfig(api_key="AIzaFakeSecret123456", workspace_dir=self.workspace)
        controller = TaskController(ActionExecutor(self.workspace))
        audio = AudioIO(backend=_FakeSoundDevice())

        class _SlowFakeSession(_FakeSession):
            async def receive(self):
                await asyncio.sleep(0.25)
                if False:  # pragma: no cover
                    yield None

        fake_session = _SlowFakeSession([])
        manager = LiveSessionManager(
            config,
            controller,
            audio=audio,
            client_factory=lambda _cfg: _FakeClient(fake_session),
        )

        async def _drive() -> None:
            try:
                await asyncio.sleep(0.05)
                # Send a short voiced segment first so an active audio stream exists, then mute.
                import math
                import struct

                samples = [
                    int(12000 * (0.6 * math.sin(2 * math.pi * 150 * i / 16000) + 0.4 * math.sin(2 * math.pi * 300 * i / 16000)))
                    for i in range(320)
                ]
                voiced_chunk = struct.pack("<320h", *samples)
                for _ in range(3):
                    audio._input_callback(voiced_chunk, 320, None, None)
                    await asyncio.sleep(0.025)

                sent_before_mute = len([c for c in fake_session.sent_realtime if "audio" in c])
                self.assertGreater(sent_before_mute, 0)

                audio.enqueue_playback(b"\x01\x02" * 16)
                self.assertEqual(audio.playback_chunk_count, 1)

                manager.mute()
                audio._input_callback(voiced_chunk, 320, None, None)
                await asyncio.sleep(0.08)

                sent_after_mute = len([c for c in fake_session.sent_realtime if "audio" in c])
                self.assertEqual(
                    sent_after_mute,
                    sent_before_mute,
                    "Muted mic audio must never be uploaded to Live session.",
                )

                manager.emergency_stop()
                self.assertEqual(audio.playback_chunk_count, 0)
            finally:
                manager.request_shutdown()

        driver = asyncio.create_task(_drive())
        exit_code = await manager.run()
        await driver

        self.assertEqual(exit_code, 0)
        self.assertTrue(
            any(call.get("audio_stream_end") is True for call in fake_session.sent_realtime)
        )


if __name__ == "__main__":
    unittest.main()
