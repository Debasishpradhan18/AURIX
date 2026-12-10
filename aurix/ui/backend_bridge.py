"""Asyncio-backed AURIX backend host bridging M0-M7 runtime with M8 desktop UI."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field
import time
import threading
from typing import Any, Callable
import uuid

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None  # type: ignore[assignment]

from aurix.actions import ActionExecutor
from aurix.audio import AudioIO, AudioState
from aurix.config import AurixConfig
from aurix.controller import TaskController, TaskState
from aurix.diagnostics import install_crash_handler
from aurix.live import LiveEvent, LiveSessionManager
from aurix.memory import TaskContextManager
from aurix.orchestrator import OrchestrationEngine, OrchestratorState, ProgressUpdate
from aurix.planner import IntentAnalyzer, TaskPlanner
from aurix.tools.builtin import (
    attach_orchestrator_tools,
    attach_recovery_tools,
    attach_workflow_tools,
    create_default_registry,
)
from aurix.ui.events import CoreVisualState, UiEventBus, derive_core_state
from aurix.ui.settings_store import UiSettings, load_ui_settings, save_ui_settings
from aurix.wake_word import WakeWordEngine


@dataclass(slots=True)
class ApprovalRequestItem:
    """Structured permission request surfaced in the Permission Center UI."""

    request_id: str
    requested_action: str
    resource: str
    reason: str
    risk_level: str
    consequences: str
    context: str
    step_id: str = ""
    source: str = "orchestrator"


@dataclass(slots=True)
class ChatMessageItem:
    """Single message displayed in the Conversation view."""

    role: str
    text: str
    timestamp: str


class AurixBackendHost:
    """Owns background asyncio event loop and M0-M7 subsystems without blocking any GUI thread."""

    def __init__(
        self,
        config: AurixConfig | None = None,
        *,
        settings_path: Any | None = None,
        client_factory: Callable[[AurixConfig], Any] | None = None,
        audio_factory: Callable[[AurixConfig, Callable[[float, str], None]], AudioIO | None] | None = None,
        headless_no_live: bool = False,
    ) -> None:
        self.config = config or AurixConfig.from_env()
        self.settings_path = settings_path or (self.config.workspace_dir / "aurix_ui_settings.json")
        self.settings: UiSettings = load_ui_settings(self.settings_path)
        self._apply_settings_to_config(self.settings)

        self._client_factory = client_factory
        self._audio_factory = audio_factory
        self.headless_no_live = headless_no_live
        self.bus = UiEventBus()
        self.crash_reports_dir = install_crash_handler(
            self.config.workspace_dir,
            secrets_to_redact=(self.config.api_key,) if self.config.api_key else (),
        )

        self.session_id = f"sess-{uuid.uuid4().hex[:8]}"
        self.started_monotonic = time.monotonic()

        self.executor = ActionExecutor(workspace_dir=self.config.workspace_dir)
        self.registry = create_default_registry(
            self.config,
            action_executor=self.executor,
            on_media_state_change=self._on_media_change,
            on_screen_notice=self._on_screen_notice,
        )
        self.controller = TaskController(
            executor=self.executor,
            registry=self.registry,
            tool_timeout_seconds=self.config.tool_timeout_seconds,
            on_state_change=self._on_task_state_change,
        )
        self.memory_manager = getattr(self.registry, "memory_manager", None)
        self.orchestrator = OrchestrationEngine(
            registry=self.registry,
            controller=self.controller,
            intent_analyzer=IntentAnalyzer(config=self.config),
            planner=TaskPlanner(self.registry, config=self.config),
            context=TaskContextManager(secrets_to_redact=(self.config.api_key,) if self.config.api_key else ()),
            memory_manager=self.memory_manager,
            on_progress=self._on_progress_update,
        )
        attach_orchestrator_tools(self.registry, self.orchestrator)

        wf_db_path = self.memory_manager.db_path if self.memory_manager is not None else self.config.memory_db_path
        self.workflow_controller = attach_workflow_tools(
            self.registry,
            self.orchestrator,
            db_path=wf_db_path,
            workspace_dir=self.config.workspace_dir,
            allowed_dirs=tuple(self.config.allowed_dirs),
            memory_manager=self.memory_manager,
            secrets_to_redact=(self.config.api_key,) if self.config.api_key else (),
            on_indicator=self._on_workflow_indicator,
        )
        self.recovery_controller = attach_recovery_tools(
            self.registry,
            self.orchestrator,
            db_path=wf_db_path,
            workspace_dir=self.config.workspace_dir,
            allowed_dirs=tuple(self.config.allowed_dirs),
            secrets_to_redact=(self.config.api_key,) if self.config.api_key else (),
            audio_probe=lambda: (True if self.headless_no_live else (self.audio is not None and self.audio.is_running)),
            live_probe=lambda: bool(self.connected),
        )
        self.workflow_observer = self.workflow_controller.observer
        self.workflow_store = self.workflow_controller.store
        self.workflow_learner = self.workflow_controller.learner
        self.workflow_executor = self.workflow_controller.executor

        self.wake_word = WakeWordEngine(
            phrase=self.settings.wake_word_phrase,
            enabled=self.settings.wake_word_enabled,
            sensitivity=self.settings.wake_word_sensitivity,
            inactivity_timeout_seconds=self.settings.inactivity_timeout_seconds,
            activation_sound_enabled=self.settings.activation_sound_enabled,
        )

        self.audio: AudioIO | None = None
        self.live: LiveSessionManager | None = None
        self.messages: deque[ChatMessageItem] = deque(maxlen=250)
        self.recent_completed_tasks: deque[dict[str, Any]] = deque(maxlen=20)
        self.recent_failed_tasks: deque[dict[str, Any]] = deque(maxlen=20)
        self.pending_approvals: list[ApprovalRequestItem] = []

        self.connected: bool = False
        self.last_error: str = ""
        self.latest_reply: str = "Ready in local standby."
        self.current_amplitude: float = 0.0
        self.screen_capture_active: bool = False

        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._live_task: asyncio.Task[Any] | None = None
        self._ready_event = threading.Event()
        self._closing = False

    def _apply_settings_to_config(self, s: UiSettings) -> None:
        if s.gemini_model.strip():
            self.config.model = s.gemini_model.strip()
        if s.preferred_browser.strip() in {"auto", "chrome", "edge", "brave", "chromium"}:
            self.config.browser_preference = s.preferred_browser.strip()
        self.config.input_device = s.input_device.strip()
        self.config.output_device = s.output_device.strip()
        self.config.memory_enabled = bool(s.memory_enabled and not s.private_session)

    # ------------------------------------------------------------------
    # Lifecycle & Async Loop Thread
    # ------------------------------------------------------------------

    def start(self, *, auto_connect_live: bool = False) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._closing = False
        self._ready_event.clear()
        self._thread = threading.Thread(
            target=self._run_loop,
            args=(auto_connect_live,),
            name="aurix-backend-loop",
            daemon=True,
        )
        self._thread.start()
        self._ready_event.wait(timeout=5.0)

    def _run_loop(self, auto_connect_live: bool) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        self._ready_event.set()
        try:
            if auto_connect_live and not self.headless_no_live:
                loop.create_task(self.connect_live_async())
            loop.run_forever()
        finally:
            pending = asyncio.all_tasks(loop)
            for t in pending:
                t.cancel()
            if pending:
                loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
            loop.run_until_complete(self._cleanup_async())
            loop.close()
            self._loop = None

    async def _cleanup_async(self) -> None:
        if self.live is not None:
            try:
                self.live.request_shutdown()
            except Exception:
                pass
        if self._live_task is not None and not self._live_task.done():
            self._live_task.cancel()
            await asyncio.gather(self._live_task, return_exceptions=True)
        await self.registry.close()
        if self.audio is not None:
            self.audio.stop()
            self.audio = None

    def shutdown(self) -> None:
        """Stop all background tasks, release AudioIO/mic streams, and close SQLite cleanly."""
        self._closing = True
        try:
            self.emergency_stop()
        except Exception:
            pass
        ran_loop_cleanup = False
        if self._loop is not None and self._loop.is_running():
            self._loop.call_soon_threadsafe(self._loop.stop)
            ran_loop_cleanup = True
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
        if not ran_loop_cleanup:
            try:
                asyncio.run(self.registry.close())
            except Exception:
                pass
        if self.audio is not None:
            self.audio.stop()
            self.audio = None
        self.connected = False

    def submit_coro(self, coro: Any) -> Any:
        if self._loop is None or not self._loop.is_running():
            raise RuntimeError("AURIX backend event loop is not running.")
        return asyncio.run_coroutine_threadsafe(coro, self._loop)

    # ------------------------------------------------------------------
    # Live Voice Connection, Standby & Conversation Controls
    # ------------------------------------------------------------------

    async def connect_live_async(self, *, text_only: bool = False) -> None:
        if self._live_task is not None and not self._live_task.done():
            return
        if self.settings.offline_mode:
            self.connected = False
            self.last_error = ""
            self.bus.emit(
                "status",
                "Offline Mode active: Gemini Live cloud connection paused; local tools remain ready.",
            )
            self.bus.emit("snapshot", "")
            return
        errors = self.config.validate_for_live()
        if errors:
            self.last_error = " ".join(errors)
            self.connected = False
            self.bus.emit("error", self.last_error)
            return

        if not text_only:
            try:
                if self._audio_factory is not None:
                    self.audio = self._audio_factory(self.config, self._on_amplitude)
                else:
                    self.audio = AudioIO(
                        input_sample_rate=self.config.input_sample_rate,
                        output_sample_rate=self.config.output_sample_rate,
                        channels=self.config.channels,
                        chunk_frames=self.config.audio_chunk_frames,
                        max_input_chunks=self.config.max_input_queue_chunks,
                        max_playback_chunks=self.config.max_playback_chunks,
                        input_device=self.config.input_device or None,
                        output_device=self.config.output_device or None,
                        duplex_mode=self.config.duplex_mode,
                        speech_hold_ms=self.config.speech_hold_ms,
                        vad_aggressiveness=self.config.vad_aggressiveness,
                        aec_filter_taps=self.config.aec_filter_taps,
                        aec_max_delay_ms=self.config.aec_max_delay_ms,
                        noise_suppression=self.settings.voice_response_enabled and self.config.noise_suppression,
                        on_error=lambda msg: self.bus.emit("error", msg),
                        on_amplitude=self._on_amplitude,
                    )
            except Exception as exc:
                self.last_error = str(exc)
                self.audio = None
                self.bus.emit("error", self.last_error)
        else:
            self.audio = None

        self.live = LiveSessionManager(
            config=self.config,
            controller=self.controller,
            audio=self.audio,
            registry=self.registry,
            orchestrator=self.orchestrator,
            memory_manager=None if self.settings.private_session else self.memory_manager,
            workflow_observer=self.workflow_observer,
            wake_word=self.wake_word,
            standby=self.settings.wake_word_enabled,
            text_only=text_only or (self.audio is None),
            client_factory=self._client_factory,
            on_event=self._on_live_event,
            on_amplitude=self._on_amplitude,
        )
        self.last_error = ""
        self._live_task = asyncio.create_task(self._run_live_guarded(), name="aurix-gui-live")

    async def _run_live_guarded(self) -> None:
        assert self.live is not None
        try:
            self.connected = True
            self.bus.emit("status", "Connecting to Gemini Live...")
            rc = await self.live.run()
            if rc != 0 and not self._closing:
                self.connected = False
                if not self.last_error:
                    self.last_error = "Gemini Live session closed or offline."
                self.bus.emit("error", self.last_error)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            self.connected = False
            self.last_error = f"AI connection error: {exc}"
            self.bus.emit("error", self.last_error)
        finally:
            self.connected = False
            self.bus.emit("snapshot", "")

    def activate_aurix(self, *, source: str = "manual_activate") -> None:
        """Activate from standby via wake word, UI button, tray, or Ctrl+Alt+A."""
        self.last_error = ""
        if self.live is not None:
            self.live.wake_up(source=source)
        else:
            self.wake_word.trigger_push_to_talk(source=source)
            self.controller.clear_stop()
            self.controller.set_state(TaskState.LISTENING)
            if self._loop is not None and not self.headless_no_live:
                self.submit_coro(self.connect_live_async())
        self.bus.emit("wake", f"Activated via {source}.")

    def toggle_mic(self) -> bool:
        """Toggle microphone mute locally without network dependency; returns new muted state."""
        if self.live is not None:
            muted = bool(self.live.audio.is_muted) if self.live.audio else False
            if muted:
                self.live.unmute()
                return False
            self.live.mute()
            return True
        if self.audio is not None:
            new_muted = not self.audio.is_muted
            self.audio.set_muted(new_muted)
            self.controller.set_state(TaskState.MUTED if new_muted else TaskState.IDLE)
            self.bus.emit("status", "Microphone muted." if new_muted else "Microphone unmuted.")
            return new_muted
        new_muted = self.controller.state != TaskState.MUTED
        self.controller.set_state(TaskState.MUTED if new_muted else TaskState.IDLE)
        return new_muted

    def emergency_stop(self) -> str:
        """Immediate local emergency stop (Ctrl+Alt+S / Stop button) independent of cloud."""
        if self.live is not None:
            self.live.emergency_stop()
        else:
            if self.workflow_observer.is_observing or self.workflow_observer.state == "paused":
                self.workflow_observer.stop_observation()
            self.orchestrator.pause_task("Stopped by local emergency shortcut.")
            if self.audio is not None:
                self.audio.clear_playback()
            self.controller.cancel_all()
        self.current_amplitude = 0.0
        self.bus.emit("stop", "Emergency stop triggered locally.")
        return "Emergency stop executed."

    @staticmethod
    def _is_cloud_only_request(cleaned: str, analysis: Any) -> bool:
        """Return True if the request depends on cloud AI/internet when running offline."""
        if getattr(analysis, "control_action", None) is not None:
            return False
        cat = str(getattr(analysis, "category", ""))
        if cat in {"web_research", "media_playback", "screen_vision", "messaging_draft"}:
            return True
        if cat == "general_assistant":
            lowered = cleaned.lower()
            local_markers = (
                "remember",
                "recall",
                "memory",
                "memories",
                "preference",
                "forget",
                "history",
                "workflow",
                "health",
                "checkpoint",
                "rollback",
                "stats",
                "cpu",
                "ram",
                "time",
                "open ",
                "close ",
                "switch ",
                "excel",
                "spreadsheet",
                "organize",
                "document",
                "presentation",
                "slides",
                "note",
                "calculator",
                "notepad",
                "volume",
            )
            return not any(m in lowered for m in local_markers)
        return False

    def send_user_message(self, text: str) -> Any:
        """Send chat text either through Live session (if connected) or autonomous orchestrator."""
        cleaned = text.strip()
        if not cleaned:
            return None
        from aurix.memory.models import utc_now_iso

        self.messages.append(ChatMessageItem(role="user", text=cleaned, timestamp=utc_now_iso()))
        self.bus.emit("chat", cleaned, role="user")

        if self._loop is None:
            return None

        async def _dispatch() -> None:
            if not self.settings.offline_mode and self.live is not None and self.connected and self.live._session is not None:
                sent = await self.live.send_text(cleaned)
                if sent:
                    return

            if self.settings.offline_mode or (not self.connected and not self.headless_no_live):
                cur_plan = self.orchestrator.context.active_plan
                analysis = self.orchestrator.intent_analyzer.analyze(
                    cleaned,
                    active_objective=cur_plan.objective if cur_plan is not None else None,
                )
                if self._is_cloud_only_request(cleaned, analysis):
                    msg = (
                        "AURIX is currently in Offline Mode (no active Gemini Live cloud connection). "
                        "Cloud reasoning, web research, YouTube playback, and multimodal screen vision are unavailable offline. "
                        "Available offline capabilities: local app launch/window control, authorized file/folder/spreadsheet/document tools, "
                        "M6 local SQLite memory, M9 system health & checkpoints, and local saved workflows."
                    )
                    self.latest_reply = msg
                    self.messages.append(ChatMessageItem(role="assistant", text=msg, timestamp=utc_now_iso()))
                    self.bus.emit("chat", msg, role="assistant")
                    self.bus.emit("snapshot", "")
                    return

            outcome = await self.orchestrator.handle_instruction(cleaned)
            self._handle_orchestration_outcome(outcome)

        return self.submit_coro(_dispatch())

    def new_conversation(self) -> None:
        self.messages.clear()
        self.orchestrator.context.clear_session()
        self.latest_reply = "Started a new conversation."
        self.bus.emit("chat_cleared", "New conversation started.")

    def resolve_approval(self, request_id: str, decision: str) -> None:
        """Handle Permission Center decision ('approve' | 'reject' | 'cancel')."""
        item = next((p for p in self.pending_approvals if p.request_id == request_id), None)
        if item is not None:
            self.pending_approvals.remove(item)
        if self._loop is None:
            return

        async def _apply() -> None:
            if decision == "cancel":
                self.orchestrator.cancel_task()
                self.bus.emit("status", "Task cancelled from Permission Center.")
                return
            approved = decision == "approve"
            outcome = await self.orchestrator.approve_pending(approved=approved)
            self._handle_orchestration_outcome(outcome)

        self.submit_coro(_apply())

    def _handle_orchestration_outcome(self, outcome: Any) -> None:
        from aurix.memory.models import utc_now_iso

        self.latest_reply = outcome.message
        self.messages.append(ChatMessageItem(role="assistant", text=outcome.message, timestamp=utc_now_iso()))
        self.bus.emit("chat", outcome.message, role="assistant")

        if outcome.state == OrchestratorState.AWAITING_APPROVAL and outcome.awaiting_approval_step is not None:
            step = outcome.awaiting_approval_step
            req = ApprovalRequestItem(
                request_id=f"apr-{uuid.uuid4().hex[:8]}",
                requested_action=step.description,
                resource=str(step.tool_args.get("target") or step.tool_args.get("folder") or step.tool_name),
                reason=outcome.message,
                risk_level=step.risk_level.upper(),
                consequences=step.expected_outcome or "Executes approved tool step.",
                context=outcome.plan.objective if outcome.plan else "",
                step_id=step.step_id,
            )
            self.pending_approvals.append(req)
            self.bus.emit("approval_requested", req.requested_action, request_id=req.request_id)
        elif outcome.state == OrchestratorState.COMPLETED:
            self.recent_completed_tasks.appendleft(
                {"objective": outcome.plan.objective if outcome.plan else "Task", "message": outcome.message}
            )
        elif outcome.state == OrchestratorState.FAILED:
            self.recent_failed_tasks.appendleft(
                {"objective": outcome.plan.objective if outcome.plan else "Task", "message": outcome.message}
            )
        self.bus.emit("snapshot", "")

    # ------------------------------------------------------------------
    # Observers & Dashboard Snapshots
    # ------------------------------------------------------------------

    def _on_live_event(self, event: LiveEvent) -> None:
        from aurix.memory.models import utc_now_iso

        if event.kind == "user_transcript":
            self.messages.append(ChatMessageItem(role="user", text=event.message, timestamp=utc_now_iso()))
            self.bus.emit("chat", event.message, role="user")
        elif event.kind == "assistant_text":
            self.latest_reply = event.message
            self.messages.append(ChatMessageItem(role="assistant", text=event.message, timestamp=utc_now_iso()))
            self.bus.emit("chat", event.message, role="assistant")
        elif event.kind == "error":
            self.last_error = event.message
            self.connected = False
            self.bus.emit("error", event.message)
        elif event.kind in {"status", "wake", "standby", "stop", "audio_state", "tool", "tool_result"}:
            if event.kind == "tool_result" and event.message.startswith("[approval_required]"):
                req = ApprovalRequestItem(
                    request_id=f"apr-{uuid.uuid4().hex[:8]}",
                    requested_action="Confirm requested tool operation",
                    resource="AURIX Assistant",
                    reason=event.message,
                    risk_level="MEDIUM",
                    consequences="Requires explicit user confirmation in conversation or Permission Center.",
                    context=self.latest_reply,
                    source="live_tool",
                )
                self.pending_approvals.append(req)
                self.bus.emit("approval_requested", req.reason, request_id=req.request_id)
            self.bus.emit(event.kind, event.message)

    def _on_task_state_change(self, state: TaskState) -> None:
        self.bus.emit("task_state", state.value)

    def _on_progress_update(self, update: ProgressUpdate) -> None:
        self.bus.emit("progress", update.message, state=update.state.value)

    def _on_media_change(self, playing: bool) -> None:
        if self.live is not None:
            self.live.notify_media_playback(playing)
        self.bus.emit("media", "playing" if playing else "idle")

    def _on_screen_notice(self, notice: str) -> None:
        self.screen_capture_active = "active" in notice.lower()
        self.bus.emit("privacy", notice, screen_active=self.screen_capture_active)

    def _on_workflow_indicator(self, indicator: str) -> None:
        self.bus.emit("workflow_indicator", indicator, observing=self.workflow_observer.is_observing)

    def _on_amplitude(self, amp: float, source: str) -> None:
        self.current_amplitude = max(0.0, min(1.0, float(amp)))
        self.bus.emit("amplitude", source, amplitude=self.current_amplitude, source=source)

    def build_dashboard_snapshot(self) -> dict[str, Any]:
        """Collect factual metrics strictly from live AURIX subsystems and psutil."""
        audio_state = self.live.audio_state if self.live is not None else AudioState.IDLE
        standby = self.live.is_standby if self.live is not None else self.settings.wake_word_enabled
        muted = (
            bool(self.audio.is_muted)
            if self.audio is not None
            else (self.controller.state == TaskState.MUTED)
        )
        core_state = derive_core_state(
            connected=self.connected,
            standby=standby,
            muted=muted,
            audio_state=audio_state,
            task_state=self.controller.state,
            orchestrator_state=self.orchestrator.state,
            workflow_observing=self.workflow_observer.is_observing,
            awaiting_approval=bool(self.pending_approvals),
            has_error=bool(self.last_error),
        )

        cpu_pct = 0.0
        ram_pct = 0.0
        ram_mb = 0.0
        if psutil is not None:
            try:
                cpu_pct = float(psutil.cpu_percent(interval=None))
                vm = psutil.virtual_memory()
                ram_pct = float(vm.percent)
                ram_mb = round(psutil.Process().memory_info().rss / (1024 * 1024), 1)
            except Exception:
                pass

        active_plan = self.orchestrator.context.active_plan
        mem_count = 0
        wf_list: list[Any] = []
        recovery_events: list[dict[str, Any]] = []
        recent_episodes: list[dict[str, Any]] = []
        if not self._closing:
            try:
                if self.memory_manager is not None and self.settings.memory_enabled and not self.settings.private_session:
                    mem_count = len(self.memory_manager.list_memories(limit=200))
                if self.memory_manager is not None:
                    recent_episodes = self.memory_manager.get_task_history(limit=25)
                wf_list = self.workflow_store.list_workflows(limit=100)
                recovery_events = self.recovery_controller.recovery_memory.list_recent_events(limit=25)
            except Exception:
                pass
        health = self.recovery_controller.health_monitor.check()
        operating_mode = (
            "OFFLINE (Local Only)"
            if (self.settings.offline_mode or not self.connected)
            else "ONLINE (Gemini Live)"
        )

        return {
            "core_state": core_state,
            "connected": self.connected,
            "offline_mode": bool(self.settings.offline_mode),
            "operating_mode": operating_mode,
            "standby": standby,
            "muted": muted,
            "amplitude": self.current_amplitude,
            "mic_status": "Muted" if muted else ("Local Standby (Not Streaming)" if standby else "Active"),
            "connection_status": (
                "Offline Mode (Local Only)"
                if self.settings.offline_mode
                else (
                    "Connected (Gemini Live)"
                    if self.connected
                    else (f"Offline / Error: {self.last_error}" if self.last_error else "Standby / Offline")
                )
            ),
            "active_plan": active_plan.to_dict() if active_plan else None,
            "completed_tasks": list(self.recent_completed_tasks)[:6],
            "failed_tasks": list(self.recent_failed_tasks)[:6],
            "cpu_percent": cpu_pct,
            "ram_percent": ram_pct,
            "app_ram_mb": ram_mb,
            "health_status": health.status,
            "health_warnings": health.warnings,
            "health_details": health.to_dict(),
            "recovery_events": recovery_events,
            "recent_episodes": recent_episodes,
            "checkpoint_count": len(getattr(self.recovery_controller.checkpoint_manager, "_checkpoints", {})),
            "session_id": self.session_id,
            "uptime_seconds": int(time.monotonic() - self.started_monotonic),
            "tool_count": len(self.registry.tool_names),
            "memory_enabled": self.settings.memory_enabled and not self.settings.private_session,
            "private_session": self.settings.private_session,
            "memory_count": mem_count,
            "workflow_count": len(wf_list),
            "workflow_observing": self.workflow_observer.is_observing,
            "workflow_obs_state": self.workflow_observer.state,
            "screen_capture_active": self.screen_capture_active,
            "pending_approval_count": len(self.pending_approvals),
            "latest_reply": self.latest_reply,
            "last_error": self.last_error,
            "crash_reports_dir": str(self.crash_reports_dir),
        }

    def update_and_save_settings(self, new_settings: UiSettings) -> list[str]:
        """Validate shortcuts, apply settings live across modules, and persist to JSON."""
        from aurix.ui.shortcuts import detect_shortcut_conflicts

        conflicts = detect_shortcut_conflicts(
            {
                "Activate AURIX": new_settings.shortcut_activate,
                "Toggle Microphone": new_settings.shortcut_toggle_mic,
                "Emergency Stop": new_settings.shortcut_emergency_stop,
            }
        )
        if conflicts:
            return conflicts

        self.settings = new_settings
        self._apply_settings_to_config(new_settings)
        self.wake_word.enabled = bool(new_settings.wake_word_enabled)
        self.wake_word.set_sensitivity(new_settings.wake_word_sensitivity)
        self.wake_word.activation_sound_enabled = bool(new_settings.activation_sound_enabled)
        self.wake_word.inactivity_timeout_seconds = max(5.0, float(new_settings.inactivity_timeout_seconds))
        if new_settings.offline_mode and self.live is not None:
            try:
                self.live.request_shutdown()
            except Exception:
                pass
            self.connected = False
        save_ui_settings(self.settings_path, new_settings)
        self.bus.emit("settings_updated", "Settings saved.")
        return []
