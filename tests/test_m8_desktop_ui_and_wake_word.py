"""M8 Acceptance, Security, Wake-Word, Settings, Tray, Mini-Assistant & UI Tests (Tests 1-15)."""

from __future__ import annotations

import asyncio
import math
import os
from pathlib import Path
import tempfile
import time
import unittest

import numpy as np

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QApplication

from aurix.actions import ActionExecutor, ActionResult
from aurix.config import AurixConfig
from aurix.controller import TaskController
from aurix.live import LiveSessionManager
from aurix.orchestrator.state import OrchestratorState
from aurix.tools.registry import ToolParam, ToolSpec
from aurix.ui.backend_bridge import AurixBackendHost
from aurix.ui.events import CoreVisualState
from aurix.ui.main_window import AurixMainWindow
from aurix.ui.settings_store import UiSettings, mask_secret, set_windows_startup
from aurix.ui.shortcuts import detect_shortcut_conflicts, parse_shortcut
from aurix.wake_word import WakeWordEngine


def _get_qapp() -> QApplication:
    return QApplication.instance() or QApplication([])


def _pcm16_tone(freq_hz: float = 440.0, amp: float = 0.25, samples: int = 320) -> bytes:
    t = np.arange(samples, dtype=np.float32) / 16000.0
    sig = amp * np.sin(2.0 * math.pi * freq_hz * t)
    return np.clip(sig * 32767.0, -32768.0, 32767.0).astype("<i2").tobytes()


class _FakeAudioStream:
    def __init__(self, *, is_muted: bool = False) -> None:
        self._muted = is_muted
        self.running = True
        self.stopped = False
        self.cleared = 0
        self.playback_chunks: list[bytes] = []

    @property
    def is_muted(self) -> bool:
        return self._muted

    def set_muted(self, m: bool) -> None:
        self._muted = m

    def is_playback_active(self) -> bool:
        return False

    def should_gate_mic(self) -> bool:
        return self._muted

    def clear_playback(self) -> int:
        self.cleared += 1
        n = len(self.playback_chunks)
        self.playback_chunks.clear()
        return n

    def enqueue_playback(self, data: bytes) -> None:
        self.playback_chunks.append(data)

    def stop(self) -> None:
        self.running = False
        self.stopped = True


class TestM8DesktopUiAndWakeWord(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = _get_qapp()

    def test_wake_word_standby_and_false_trigger_prevention(self) -> None:
        # TEST 2 & 3 helper: Verify cooldown, disable flag, multi-syllable 'Hey Aurix' cadence & PTT
        wakes: list[str] = []
        ww = WakeWordEngine(sensitivity=0.7, cooldown_seconds=2.0, on_wake=lambda r: wakes.append(r.source))
        silence = b"\x00" * 640
        voiced = _pcm16_tone(320.0, 0.35, 320)

        # Single brief impulse must NOT falsely activate wake word
        for _ in range(30):
            ww.feed_pcm_16k(silence, now=10.0)
        res_noise = ww.feed_pcm_16k(voiced, now=10.0)
        self.assertFalse(res_noise.detected)

        # Two voiced bursts ("Hey" + "Aurix") separated by pause followed by silence tail -> triggers!
        t = 12.0
        for _ in range(6):
            ww.feed_pcm_16k(voiced, now=t)
        for _ in range(4):
            ww.feed_pcm_16k(silence, now=t)
        for _ in range(12):
            ww.feed_pcm_16k(voiced, now=t)
        detected = False
        for _ in range(8):
            r = ww.feed_pcm_16k(silence, now=t)
            if r.detected:
                detected = True
                break
        self.assertTrue(detected)
        self.assertEqual(len(wakes), 1)

        # Cooldown prevents immediate double trigger
        for _ in range(25):
            r2 = ww.feed_pcm_16k(voiced, now=12.5)
            self.assertFalse(r2.detected)

        # Push-to-talk always works
        ptt = ww.trigger_push_to_talk(source="ctrl_alt_a")
        self.assertTrue(ptt.detected)

    def test_standby_blocks_cloud_audio_transmission(self) -> None:
        # TEST 3: Standby mode MUST NOT transmit mic PCM chunks to Gemini Live
        async def _run() -> None:
            with tempfile.TemporaryDirectory() as tmp:
                cfg = AurixConfig(api_key="test-key", workspace_dir=Path(tmp))
                ctrl = TaskController(executor=ActionExecutor(workspace_dir=Path(tmp)))
                sent_audio: list[bytes] = []

                class _FakeAudio(_FakeAudioStream):
                    def __init__(self) -> None:
                        super().__init__()
                        self._frames = [
                            type("Frame", (), {"pcm_bytes": _pcm16_tone(300.0, 0.35), "speech_detected": True})()
                            for _ in range(3)
                        ]

                    async def read_processed_chunk(self, timeout: float = 0.08):
                        await asyncio.sleep(0.01)
                        return self._frames.pop(0) if self._frames else None

                class _FakeSession:
                    async def send_realtime_input(self, **kwargs):
                        if "audio" in kwargs:
                            sent_audio.append(kwargs["audio"])

                    async def send_tool_response(self, **_kwargs):
                        return None

                    async def receive(self):
                        await asyncio.sleep(0.15)
                        if False:
                            yield None

                class _FakeCtx:
                    async def __aenter__(self):
                        return _FakeSession()

                    async def __aexit__(self, *_a):
                        return False

                class _FakeClient:
                    def __init__(self) -> None:
                        self.aio = type(
                            "Aio",
                            (),
                            {"live": type("Live", (), {"connect": lambda _s, model, config: _FakeCtx()})()},
                        )()

                ww = WakeWordEngine(enabled=True)
                audio = _FakeAudio()
                mgr = LiveSessionManager(
                    cfg,
                    ctrl,
                    audio=audio,  # type: ignore[arg-type]
                    wake_word=ww,
                    standby=True,
                    client_factory=lambda _c: _FakeClient(),
                )
                mgr.audio.start = lambda _loop: None  # type: ignore[method-assign]
                task = asyncio.create_task(mgr.run_once())
                await asyncio.sleep(0.12)
                mgr.request_shutdown()
                await asyncio.gather(task, return_exceptions=True)
                self.assertEqual(len(sent_audio), 0)

        asyncio.run(_run())

    def test_acceptance_desktop_ui_all_workflows_and_lifecycle(self) -> None:
        # Tests 1, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15 end-to-end with offscreen PySide6 GUI
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            cfg = AurixConfig(api_key="AIzaSySecretKeyShouldNeverShow1234", workspace_dir=ws)
            backend = AurixBackendHost(config=cfg, headless_no_live=True)

            # Register fast mocked open_app / search_google / sensitive tool for deterministic Tests 5, 6, 9, 10
            async def _fake_open_app(app_name: str, *, action_id: str) -> ActionResult:
                return ActionResult(
                    action_id=action_id,
                    tool_name="open_app",
                    status="verified",
                    ok=True,
                    message=f"Opened {app_name}",
                )

            async def _fake_search(query: str, browser: str = "auto", new_tab: bool = True, *, action_id: str) -> ActionResult:
                return ActionResult(
                    action_id=action_id,
                    tool_name="browser_search_google",
                    status="verified",
                    ok=True,
                    message=f"Found tutorials for {query}",
                    evidence={"results": [{"title": "ML Guide", "url": "https://example.com"}]},
                )

            backend.registry.register(
                ToolSpec(
                    name="open_app",
                    description="mock open",
                    params=(ToolParam("app_name", "string", "app", required=True),),
                    handler=_fake_open_app,
                )
            )
            backend.registry.register(
                ToolSpec(
                    name="browser_search_google",
                    description="mock search",
                    params=(
                        ToolParam("query", "string", "q", required=True),
                        ToolParam("browser", "string", "b", required=False),
                        ToolParam("new_tab", "boolean", "n", required=False),
                    ),
                    handler=_fake_search,
                )
            )
            backend.audio = _FakeAudioStream()  # type: ignore[assignment]
            backend.start(auto_connect_live=False)

            window = AurixMainWindow(backend)
            try:
                # TEST 1 & 4: Launch desktop app + real audio-reactive AI Core orb states
                window.show()
                self.app.processEvents()
                self.assertTrue(window.isVisible())
                backend._on_amplitude(0.75, "speaker")
                window.page_dashboard.core_orb.set_backend_state(CoreVisualState.SPEAKING, 0.75)
                self.assertAlmostEqual(window.page_dashboard.core_orb.amplitude, 0.75, places=2)
                window.page_dashboard.core_orb.repaint()

                # TEST 5 & 6: Multi-step task & TasksPage inspection (strictly inside temp workspace)
                fut = backend.submit_coro(
                    backend.orchestrator.handle_instruction("Search Google for quantum sensor fusion and prepare a research report in workspace")
                )
                outcome = fut.result(timeout=5.0)
                self.assertEqual(outcome.state, OrchestratorState.COMPLETED, outcome.message)
                backend._handle_orchestration_outcome(outcome)
                self.app.processEvents()
                window.refresh_all()
                self.assertGreater(window.page_tasks.steps_table.rowCount(), 0)

                # TEST 7: View, update, delete M6 memory via MemoryWorkflowPage & backend
                assert backend.memory_manager is not None
                res_mem = backend.memory_manager.remember("I prefer Brave browser")
                mem_id = res_mem["memory"]["memory_id"]
                window.switch_page(3)
                window.page_memory_wf.refresh_memory_view()
                self.assertGreaterEqual(window.page_memory_wf.mem_table.rowCount(), 1)
                backend.memory_manager.update_memory(mem_id, "I prefer Chrome browser")
                self.assertIn("Chrome", backend.memory_manager.get_memory(mem_id).content if hasattr(backend.memory_manager, "get_memory") else backend.memory_manager.store.get_memory(mem_id).content)
                backend.memory_manager.forget(memory_id=mem_id)
                window.page_memory_wf.refresh_memory_view()
                self.assertIsNone(backend.memory_manager.store.get_memory(mem_id))

                # TEST 8: Retrieve & execute approved M7 workflow
                backend.workflow_observer.start_observation("Quick Search Flow", confirmed=True)
                backend.workflow_observer.observe_tool_event("browser_search_google", {"query": "quantum ai"}, result_ok=True)
                backend.workflow_observer.stop_observation()
                wf, _ = backend.workflow_controller.extractor.extract_workflow(backend.workflow_observer.last_completed_session)
                assert wf is not None
                backend.workflow_store.save_workflow(wf)
                window.page_memory_wf.refresh_workflow_view(backend.build_dashboard_snapshot())
                self.assertGreaterEqual(window.page_memory_wf.wf_table.rowCount(), 1)
                wf_fut = backend.submit_coro(backend.workflow_executor.execute_workflow(wf.name, approved=True))
                wf_out = wf_fut.result(timeout=5.0)
                self.assertEqual(wf_out.state, OrchestratorState.COMPLETED)

                # TEST 9: Reject sensitive action in Permission Center (cannot bypass policy)
                scr_fut = backend.submit_coro(backend.orchestrator.handle_instruction("Describe what is currently on my screen"))
                scr_out = scr_fut.result(timeout=5.0)
                self.assertEqual(scr_out.state, OrchestratorState.AWAITING_APPROVAL)
                backend._handle_orchestration_outcome(scr_out)
                self.assertEqual(len(backend.pending_approvals), 1)
                req_id = backend.pending_approvals[0].request_id
                window.page_permissions.refresh_approvals(backend.pending_approvals)
                window.page_permissions.decision_made.emit(req_id, "reject")
                self.app.processEvents()
                time.sleep(0.15)
                self.assertEqual(len(backend.pending_approvals), 0)
                self.assertEqual(backend.orchestrator.state, OrchestratorState.CANCELLED)

                # TEST 10: Emergency stop shortcut cancels ongoing task locally
                backend.workflow_observer.start_observation("Cancel Observe", confirmed=True)
                window._on_emergency_stop()
                self.assertFalse(backend.workflow_observer.is_observing)

                # TEST 11: Minimize throttles orb animation; restore unthrottles
                window.page_dashboard.core_orb.set_minimized(True)
                self.assertFalse(window.page_dashboard.core_orb._timer.isActive())
                window.restore_from_tray()
                self.assertFalse(window.page_dashboard.core_orb.minimized)

                # TEST 12: Floating Mini Assistant drag/position persistence & state sync
                window.toggle_mini_assistant()
                self.assertTrue(window.mini_window.isVisible())
                window.mini_window.position_changed.emit(120, 140)
                self.assertEqual(backend.settings.mini_x, 120)
                self.assertEqual(backend.settings.mini_y, 140)

                # TEST 13: Graceful offline / connection error handling
                backend._on_live_event(type("E", (), {"kind": "error", "message": "Network unreachable (offline)"})())
                snap_err = backend.build_dashboard_snapshot()
                self.assertEqual(snap_err["core_state"], CoreVisualState.ERROR)
                self.assertIn("offline", snap_err["last_error"].lower())

                # TEST 14: Settings persistence & API key masking & shortcut conflicts
                conflicts = detect_shortcut_conflicts({"A": "Ctrl+Alt+A", "B": "alt+ctrl+a", "C": "Ctrl+Alt+S"})
                self.assertTrue(conflicts)
                self.assertEqual(parse_shortcut("Ctrl+Alt+A")[1], ord("A"))

                masked = mask_secret(cfg.api_key)
                self.assertNotIn("AIzaSySecretKey", masked)
                self.assertIn("1234", masked)

                recorded_reg: list[tuple[bool, str]] = []
                ok_su, _ = set_windows_startup(True, reg_handler=lambda en, cmd: recorded_reg.append((en, cmd)))
                self.assertTrue(ok_su)
                self.assertTrue(recorded_reg[0][0])

                new_s = UiSettings(
                    gemini_model="gemini-2.5-flash",
                    wake_word_sensitivity=0.85,
                    theme="midnight_violet",
                    reduced_motion=True,
                    mini_x=120,
                    mini_y=140,
                )
                errs = backend.update_and_save_settings(new_s)
                self.assertEqual(errs, [])
                raw_json = backend.settings_path.read_text(encoding="utf-8")
                self.assertNotIn("AIzaSySecretKey", raw_json)

                # TEST 15: Clean exit releases audio and stops background thread
                audio_ref = backend.audio
                window.exit_application()
                self.app.processEvents()
                self.assertTrue(audio_ref.stopped)  # type: ignore[union-attr]
                self.assertIsNone(backend._thread)
            finally:
                if backend._thread is not None:
                    backend.shutdown()

            # Reopen fresh AurixBackendHost -> Verify settings persisted across restart (TEST 14)
            reopened = AurixBackendHost(config=cfg, headless_no_live=True)
            try:
                self.assertEqual(reopened.settings.gemini_model, "gemini-2.5-flash")
                self.assertAlmostEqual(reopened.settings.wake_word_sensitivity, 0.85)
                self.assertEqual(reopened.settings.theme, "midnight_violet")
                self.assertTrue(reopened.settings.reduced_motion)
                self.assertEqual(reopened.settings.mini_x, 120)
            finally:
                reopened.shutdown()


if __name__ == "__main__":
    unittest.main()
