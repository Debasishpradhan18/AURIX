"""Gemini Live API session adapter with echo-safe duplex audio, VAD gating, and tool dispatch."""

from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
import logging
from typing import Any, Callable

try:
    from google import genai
    from google.genai import types
except ImportError:  # pragma: no cover - verified during runtime/tests
    genai = None  # type: ignore[assignment]
    types = None  # type: ignore[assignment]

from aurix.audio import AudioIO, AudioState
from aurix.config import AurixConfig
from aurix.controller import TaskController, TaskState
from aurix.security import redact_secrets
from aurix.tools.registry import ToolRegistry
from aurix.wake_word import WakeWordEngine, build_chime_pcm_24k

logger = logging.getLogger("aurix.live")


@dataclass(slots=True)
class LiveEvent:
    """Structured UI/CLI notification emitted by the Live adapter."""

    kind: str
    message: str


def build_tool_declarations(registry: ToolRegistry | None = None) -> list[Any]:
    """Build typed Gemini Live function declarations from ToolRegistry or MVP fallback."""
    if registry is not None:
        return registry.build_gemini_tools()
    if types is None:
        raise RuntimeError("google-genai is not installed.")

    return [
        types.Tool(
            function_declarations=[
                types.FunctionDeclaration(
                    name="open_app",
                    description=(
                        "Attempt to launch an approved local Windows desktop application. "
                        "Allowed values: notepad, calculator, explorer."
                    ),
                    parameters=types.Schema(
                        type=types.Type.OBJECT,
                        properties={
                            "app_name": types.Schema(
                                type=types.Type.STRING,
                                description="Application name: 'notepad', 'calculator', or 'explorer'.",
                            ),
                        },
                        required=["app_name"],
                    ),
                    behavior=types.Behavior.BLOCKING,
                ),
                types.FunctionDeclaration(
                    name="get_local_time",
                    description="Get the current verified local system time, date, and timezone.",
                    parameters=types.Schema(
                        type=types.Type.OBJECT,
                        properties={},
                    ),
                    behavior=types.Behavior.BLOCKING,
                ),
                types.FunctionDeclaration(
                    name="create_note",
                    description=(
                        "Create a new UTF-8 text note in the approved workspace without overwriting "
                        "existing files."
                    ),
                    parameters=types.Schema(
                        type=types.Type.OBJECT,
                        properties={
                            "title": types.Schema(
                                type=types.Type.STRING,
                                description="Short safe note title without path separators.",
                            ),
                            "content": types.Schema(
                                type=types.Type.STRING,
                                description="Full UTF-8 text contents to write into the note.",
                            ),
                        },
                        required=["title", "content"],
                    ),
                    behavior=types.Behavior.BLOCKING,
                ),
            ]
        )
    ]


def build_live_config(
    config: AurixConfig,
    *,
    text_only: bool = False,
    registry: ToolRegistry | None = None,
    system_instruction_override: str | None = None,
) -> Any:
    """Create the Gemini LiveConnectConfig for voice or text-only fallback mode."""
    if types is None:
        raise RuntimeError("google-genai is not installed.")

    modality = types.Modality.TEXT if text_only else types.Modality.AUDIO
    kwargs: dict[str, Any] = {
        "response_modalities": [modality],
        "system_instruction": system_instruction_override or config.system_instruction,
        "tools": build_tool_declarations(registry=registry),
    }
    if not text_only and hasattr(types, "RealtimeInputConfig"):
        kwargs["realtime_input_config"] = types.RealtimeInputConfig(
            automatic_activity_detection=types.AutomaticActivityDetection(
                disabled=False,
                prefix_padding_ms=300,
                silence_duration_ms=700,
            ),
            activity_handling=types.ActivityHandling.START_OF_ACTIVITY_INTERRUPTS,
        )
    return types.LiveConnectConfig(**kwargs)


def _make_default_client(config: AurixConfig) -> Any:
    if genai is None:
        raise RuntimeError("google-genai is not installed.")
    return genai.Client(
        api_key=config.api_key,
        http_options={"api_version": config.api_version},
    )


def _build_function_response(name: str, call_id: str | None, payload: dict[str, Any]) -> Any:
    if types is not None:
        return types.FunctionResponse(name=name, id=call_id, response=payload)
    return {"name": name, "id": call_id, "response": payload}


def _build_audio_blob(chunk: bytes, sample_rate: int) -> Any:
    mime = f"audio/pcm;rate={sample_rate}"
    if types is not None:
        return types.Blob(data=chunk, mime_type=mime)
    return {"data": chunk, "mime_type": mime}


class LiveSessionManager:
    """Manages Gemini Live WebSocket lifecycle, echo-safe audio, interruptions, and tools."""

    def __init__(
        self,
        config: AurixConfig,
        controller: TaskController,
        *,
        audio: AudioIO | None = None,
        registry: ToolRegistry | None = None,
        orchestrator: Any | None = None,
        memory_manager: Any | None = None,
        workflow_observer: Any | None = None,
        wake_word: WakeWordEngine | None = None,
        standby: bool = False,
        text_only: bool = False,
        client_factory: Callable[[AurixConfig], Any] | None = None,
        on_event: Callable[[LiveEvent], None] | None = None,
        on_amplitude: Callable[[float, str], None] | None = None,
    ) -> None:
        self.config = config
        self.controller = controller
        self.audio = audio
        self.registry = registry or controller.registry
        self.orchestrator = orchestrator
        self.memory_manager = memory_manager or getattr(self.registry, "memory_manager", None)
        self.workflow_observer = workflow_observer or getattr(self.registry, "workflow_observer", None)
        self.wake_word = wake_word
        self._standby = bool(standby)
        self.text_only = text_only
        self._client_factory = client_factory or _make_default_client
        self._on_event = on_event
        self._on_amplitude = on_amplitude

        self.audio_state: AudioState = AudioState.IDLE
        self._session: Any = None
        self._stop_event = asyncio.Event()
        self._tool_queue: asyncio.Queue[tuple[str, str | None, dict[str, Any]]] = asyncio.Queue(
            maxsize=16
        )
        self._mic_streaming_active = False
        self._server_turn_complete = True
        self._barge_in_frames = 0
        self._pre_roll: deque[bytes] = deque(maxlen=10)
        self._barge_in_buffer: deque[bytes] = deque(maxlen=3)
        self._media_playing = False
        self._closing = False

    @property
    def is_standby(self) -> bool:
        """Return True while AURIX is in local wake-word standby (zero cloud audio streaming)."""
        return self._standby

    def enter_standby(self, reason: str = "Returned to wake-word standby.") -> None:
        """Pause cloud audio streaming locally until wake word or push-to-talk activates."""
        self._standby = True
        self._pre_roll.clear()
        self._barge_in_buffer.clear()
        self._barge_in_frames = 0
        if self.wake_word is not None:
            self.wake_word.reset_window()
        self._set_audio_state(AudioState.IDLE)
        self._emit("standby", reason)

    def wake_up(self, *, source: str = "push_to_talk") -> None:
        """Exit standby locally, optionally play activation chime, and enable listening."""
        self._standby = False
        if self.wake_word is not None:
            self.wake_word.mark_activity()
            if self.wake_word.activation_sound_enabled and self.audio is not None and not self.text_only:
                self.audio.enqueue_playback(build_chime_pcm_24k())
        self.controller.clear_stop()
        self._set_audio_state(AudioState.LISTENING)
        self.controller.set_state(TaskState.LISTENING)
        self._emit("wake", f"AURIX activated ({source}).")

    def notify_media_playback(self, playing: bool) -> None:
        """Adjust VAD strictness or mute during external media playback to reduce feedback."""
        self._media_playing = bool(playing)
        if self.audio is None:
            return
        if self._media_playing:
            if self.config.mute_on_media_playback:
                self.mute()
                self._emit("status", "Media playback active; microphone auto-muted (use /unmute to speak).")
            else:
                # Raise WebRTC VAD aggressiveness to strictest setting (3) during external media playback.
                self.audio.dsp.vad.aggressiveness = 3
                if self.audio.dsp.vad._vad is not None:
                    self.audio.dsp.vad._vad.set_mode(3)
                self._emit(
                    "status",
                    "Media playback active; raised VAD strictness (headphones or /mute recommended on speakers).",
                )
        else:
            restored = max(0, min(3, int(self.config.vad_aggressiveness)))
            self.audio.dsp.vad.aggressiveness = restored
            if self.audio.dsp.vad._vad is not None:
                self.audio.dsp.vad._vad.set_mode(restored)

    def _emit(self, kind: str, message: str) -> None:
        safe_msg = redact_secrets(message, [self.config.api_key])
        if self._on_event is not None:
            try:
                self._on_event(LiveEvent(kind=kind, message=safe_msg))
            except Exception:
                logger.debug("Event handler error", exc_info=True)

    def _set_audio_state(self, new_state: AudioState) -> None:
        if self.audio_state != new_state:
            self.audio_state = new_state
            self._emit("audio_state", new_state.value)

    def mute(self) -> None:
        """Mute microphone locally immediately."""
        if self.audio is not None:
            self.audio.set_muted(True)
        self._pre_roll.clear()
        self._barge_in_buffer.clear()
        self._barge_in_frames = 0
        self._set_audio_state(AudioState.MUTED)
        self.controller.set_state(TaskState.MUTED)
        self._emit("status", "Microphone muted locally (no audio is being sent).")

    def unmute(self) -> None:
        """Unmute microphone locally."""
        if self.audio is not None:
            self.audio.set_muted(False)
            next_state = (
                AudioState.SPEAKING if self.audio.is_playback_active() else AudioState.LISTENING
            )
        else:
            next_state = AudioState.LISTENING
        self._set_audio_state(next_state)
        self.controller.set_state(
            TaskState.SPEAKING if next_state == AudioState.SPEAKING else TaskState.LISTENING
        )
        self._emit("status", "Microphone unmuted.")

    def emergency_stop(self) -> None:
        """Stop playback, pause tasks, halt workflow observation, and cancel actions immediately."""
        if self.workflow_observer is not None:
            try:
                if getattr(self.workflow_observer, "is_observing", False) or getattr(self.workflow_observer, "state", "") == "paused":
                    self.workflow_observer.stop_observation()
            except Exception:
                pass
        if self.orchestrator is not None:
            try:
                self.orchestrator.pause_task("Paused by local emergency stop.")
            except Exception:
                pass
        dropped_audio = 0
        if self.audio is not None:
            dropped_audio = self.audio.clear_playback()

        self._pre_roll.clear()
        self._barge_in_buffer.clear()
        self._barge_in_frames = 0
        self._server_turn_complete = True

        drained_tools = 0
        while not self._tool_queue.empty():
            try:
                self._tool_queue.get_nowait()
                self._tool_queue.task_done()
                drained_tools += 1
            except asyncio.QueueEmpty:
                break

        cancelled_ids = self.controller.cancel_all()
        if self.audio is not None and self.audio.is_muted:
            self._set_audio_state(AudioState.MUTED)
        elif dropped_audio > 0:
            self._set_audio_state(AudioState.INTERRUPTED)
        else:
            self._set_audio_state(AudioState.IDLE)

        self._emit(
            "stop",
            f"Emergency stop: cleared {dropped_audio} audio chunks, "
            f"drained {drained_tools} queued tools, cancelled {len(cancelled_ids)} active actions.",
        )

    def request_shutdown(self) -> None:
        """Signal the session loop to close cleanly."""
        self._closing = True
        self._stop_event.set()
        self.emergency_stop()

    async def send_text(self, text: str) -> bool:
        """Send a user text message to the active Live session."""
        cleaned = text.strip()
        if not cleaned:
            return False
        if self._session is None:
            self._emit("error", "Cannot send message: Live session is not connected.")
            return False

        self.controller.clear_stop()
        self._set_audio_state(AudioState.THINKING)
        self.controller.set_state(TaskState.THINKING)
        try:
            if self.orchestrator is not None and hasattr(self.orchestrator, "context"):
                self.orchestrator.context.record_turn("user", cleaned)
            await self._session.send_realtime_input(text=cleaned)
            return True
        except Exception as exc:
            self._emit("error", f"Failed to send text input: {exc}")
            return False

    async def _end_audio_stream_if_active(self, session: Any) -> None:
        if self._mic_streaming_active:
            self._mic_streaming_active = False
            try:
                await session.send_realtime_input(audio_stream_end=True)
            except Exception:
                pass

    async def _send_pcm_chunk(self, session: Any, pcm_bytes: bytes) -> None:
        blob = _build_audio_blob(pcm_bytes, self.config.input_sample_rate)
        await session.send_realtime_input(audio=blob)
        self._mic_streaming_active = True

    async def _audio_sender_loop(self, session: Any) -> None:
        """Process mic audio with AEC/NS/VAD and gate echo during playback."""
        if self.audio is None or self.text_only:
            return

        while not self._stop_event.is_set():
            if self.audio.is_muted:
                self._set_audio_state(AudioState.MUTED)
                await self._end_audio_stream_if_active(session)
                self._pre_roll.clear()
                self._barge_in_buffer.clear()
                self._barge_in_frames = 0
                await asyncio.sleep(0.05)
                continue

            frame = await self.audio.read_processed_chunk(timeout=0.08)

            playback_active = self.audio.is_playback_active()
            if not playback_active and self._server_turn_complete:
                if self.audio_state in {AudioState.SPEAKING, AudioState.INTERRUPTED}:
                    self._set_audio_state(AudioState.LISTENING)
                    if self.controller.state not in {
                        TaskState.EXECUTING,
                        TaskState.VERIFYING,
                        TaskState.CANCELLED,
                    }:
                        self.controller.set_state(TaskState.LISTENING)

            if self.audio.should_gate_mic():
                if playback_active:
                    self._set_audio_state(AudioState.SPEAKING)
                await self._end_audio_stream_if_active(session)
                self._pre_roll.clear()
                self._barge_in_buffer.clear()
                self._barge_in_frames = 0
                continue

            if frame is None:
                if (
                    not self._standby
                    and self.wake_word is not None
                    and self.wake_word.enabled
                    and self._server_turn_complete
                    and not playback_active
                    and not self._mic_streaming_active
                    and self.wake_word.check_inactivity_expired()
                ):
                    self.enter_standby("Inactivity timeout reached; returned to local standby.")
                continue

            if self._on_amplitude is not None:
                try:
                    import numpy as np  # lightweight RMS meter
                    samples = np.frombuffer(frame.pcm_bytes, dtype=np.int16).astype(np.float32) / 32768.0
                    amp = min(1.0, float(np.sqrt(np.mean(samples * samples))) * 5.0) if samples.size else 0.0
                    self._on_amplitude(amp, "mic")
                except Exception:
                    pass

            if self._standby:
                # Privacy invariant: never transmit mic audio to Gemini while in standby!
                await self._end_audio_stream_if_active(session)
                self._pre_roll.clear()
                self._barge_in_buffer.clear()
                self._barge_in_frames = 0
                if self.wake_word is not None and self.wake_word.enabled:
                    wake_res = self.wake_word.feed_pcm_16k(frame.pcm_bytes)
                    if wake_res.detected:
                        self.wake_up(source=wake_res.source or "wake_word")
                continue

            try:
                if self.wake_word is not None and (frame.speech_detected or playback_active):
                    self.wake_word.mark_activity()
                if playback_active:
                    # Full-duplex or converged auto mode while AURIX is speaking:
                    # Suppress residual echo/noise frames; only allow confirmed user speech barge-in.
                    if not frame.speech_detected:
                        self._barge_in_frames = 0
                        self._barge_in_buffer.clear()
                        continue

                    self._barge_in_frames += 1
                    self._barge_in_buffer.append(frame.pcm_bytes)
                    # Require >= 2 consecutive speech frames (40 ms) to ignore transient clicks.
                    if self._barge_in_frames < 2:
                        continue

                    # Natural spoken user interruption: stop local speaker output immediately.
                    self.audio.clear_playback()
                    self._server_turn_complete = True
                    self._set_audio_state(AudioState.INTERRUPTED)
                    self.controller.set_state(TaskState.INTERRUPTED)
                    self._emit("status", "User speech interrupted AURIX playback.")

                    while self._barge_in_buffer:
                        await self._send_pcm_chunk(session, self._barge_in_buffer.popleft())
                    self._barge_in_frames = 0
                    continue

                # Normal listening path (speaker is silent): use VAD + pre-roll to avoid
                # sending background room noise that could trigger spurious server turns.
                if frame.speech_detected:
                    if self.audio_state != AudioState.LISTENING:
                        self._set_audio_state(AudioState.LISTENING)
                        self.controller.set_state(TaskState.LISTENING)
                    while self._pre_roll:
                        await self._send_pcm_chunk(session, self._pre_roll.popleft())
                    await self._send_pcm_chunk(session, frame.pcm_bytes)
                else:
                    self._pre_roll.append(frame.pcm_bytes)
                    if self._mic_streaming_active:
                        await self._end_audio_stream_if_active(session)
                        self._set_audio_state(AudioState.THINKING)
                        self.controller.set_state(TaskState.THINKING)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._emit("error", f"Audio upload error: {exc}")
                return

    async def _tool_worker_loop(self, session: Any) -> None:
        """Execute queued tool calls off the receive loop so interruptions remain responsive."""
        while not self._stop_event.is_set():
            try:
                tool_name, call_id, args = await asyncio.wait_for(
                    self._tool_queue.get(), timeout=0.2
                )
            except asyncio.TimeoutError:
                continue

            try:
                self._emit("tool", f"Running tool '{tool_name}'...")
                result = await self.controller.execute_tool(
                    tool_name,
                    args,
                    action_id=call_id,
                )
                self._emit("tool_result", f"[{result.status}] {result.message}")

                if call_id is None:
                    logger.warning("Received tool call '%s' without an id; skipping response.", tool_name)
                    continue

                fn_resp = _build_function_response(tool_name, call_id, result.to_dict())
                await session.send_tool_response(function_responses=[fn_resp])
                await self._record_direct_tool_episode(tool_name, args, result)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._emit("error", f"Tool dispatch error for '{tool_name}': {exc}")
            finally:
                self._tool_queue.task_done()

    _SKIP_EPISODE_TOOLS: frozenset[str] = frozenset(
        {
            "run_autonomous_task",
            "manage_task_execution",
            "recall_information",
            "search_memory",
            "list_memories",
            "get_task_history",
            "retrieve_user_preferences",
            "remember_information",
            "update_memory",
            "forget_information",
        }
    )

    async def _record_direct_tool_episode(
        self,
        tool_name: str,
        args: dict[str, Any],
        result: Any,
    ) -> None:
        """Persist direct Gemini Live tool executions into episodic memory and active workflow observation."""
        ok = bool(getattr(result, "ok", False))
        message = str(getattr(result, "message", ""))
        if self.workflow_observer is not None and getattr(self.workflow_observer, "is_observing", False):
            try:
                await asyncio.to_thread(
                    self.workflow_observer.observe_tool_event,
                    tool_name,
                    args,
                    result_ok=ok,
                    result_message=message,
                )
            except Exception:
                logger.debug("Workflow observer hook error", exc_info=True)

        if self.memory_manager is None or tool_name in self._SKIP_EPISODE_TOOLS:
            return
        status = getattr(result, "status", "")
        if status in {"approval_required", "cancelled"}:
            return
        try:
            artifacts = list(getattr(result, "artifact_paths", ()) or ())
            brief_arg = (
                args.get("app_name")
                or args.get("query")
                or args.get("title")
                or args.get("url")
                or args.get("folder")
                or args.get("target")
                or ""
            )
            title = f"{tool_name}: {brief_arg}" if brief_arg else tool_name
            await self.memory_manager.record_episode_async(
                episode_type="completed_task" if ok else "recoverable_error",
                title=title[:120],
                summary=message,
                outcome_status="completed" if ok else "failed",
                errors=[] if ok else [message],
                artifact_paths=artifacts,
                source="live_tool",
            )
            if ok:
                await asyncio.to_thread(self.memory_manager.record_tool_usage, tool_name)
        except Exception:
            logger.debug("Failed to record direct tool episode", exc_info=True)

    async def _enqueue_tool_call(self, fn_call: Any) -> None:
        name = getattr(fn_call, "name", "")
        call_id = getattr(fn_call, "id", None)
        args = getattr(fn_call, "args", None) or {}
        self.controller.clear_stop()
        try:
            self._tool_queue.put_nowait((str(name), call_id, dict(args)))
        except asyncio.QueueFull:
            self._emit("error", f"Tool queue full; dropped '{name}'.")

    async def _handle_server_message(self, message: Any) -> None:
        """Process one LiveServerMessage without blocking on tool execution."""
        if getattr(message, "setup_complete", None) is not None:
            initial_state = (
                AudioState.MUTED
                if (self.audio is not None and self.audio.is_muted)
                else AudioState.LISTENING
            )
            self._set_audio_state(initial_state)
            self.controller.set_state(
                TaskState.MUTED if initial_state == AudioState.MUTED else TaskState.LISTENING
            )
            self._emit("status", "Live session ready.")

        go_away = getattr(message, "go_away", None)
        if go_away is not None:
            self._emit("status", "Server requested session close (go_away).")

        tool_call = getattr(message, "tool_call", None)
        if tool_call is not None:
            for fn_call in getattr(tool_call, "function_calls", None) or []:
                await self._enqueue_tool_call(fn_call)

        cancellation = getattr(message, "tool_call_cancellation", None)
        if cancellation is not None:
            ids = getattr(cancellation, "ids", None) or []
            if ids:
                self._emit("status", f"Model cancelled tool calls: {', '.join(ids)}")
                self.controller.cancel_all()

        server_content = getattr(message, "server_content", None)
        if server_content is None:
            return

        if getattr(server_content, "interrupted", False):
            if self.audio is not None:
                self.audio.clear_playback()
            self._server_turn_complete = True
            self._set_audio_state(AudioState.INTERRUPTED)
            self.controller.set_state(TaskState.INTERRUPTED)
            self._emit("status", "Playback interrupted by user speech.")

        input_tx = getattr(server_content, "input_transcription", None)
        if input_tx is not None and getattr(input_tx, "text", None):
            if self.orchestrator is not None and hasattr(self.orchestrator, "context"):
                self.orchestrator.context.record_turn("user", input_tx.text)
            self._emit("user_transcript", input_tx.text)

        output_tx = getattr(server_content, "output_transcription", None)
        if output_tx is not None and getattr(output_tx, "text", None):
            if self.orchestrator is not None and hasattr(self.orchestrator, "context"):
                self.orchestrator.context.record_turn("assistant", output_tx.text)
            self._emit("assistant_text", output_tx.text)

        model_turn = getattr(server_content, "model_turn", None)
        if model_turn is not None:
            for part in getattr(model_turn, "parts", None) or []:
                inline_data = getattr(part, "inline_data", None)
                if inline_data is not None and getattr(inline_data, "data", None):
                    if self.audio is not None and not self.text_only:
                        self._server_turn_complete = False
                        self._set_audio_state(AudioState.SPEAKING)
                        self.controller.set_state(TaskState.SPEAKING)
                        self.audio.enqueue_playback(inline_data.data)

                text = getattr(part, "text", None)
                if text:
                    self._emit("assistant_text", text)

                fn_call = getattr(part, "function_call", None)
                if fn_call is not None:
                    await self._enqueue_tool_call(fn_call)

        if getattr(server_content, "turn_complete", False):
            self._server_turn_complete = True
            playback_still_going = (
                self.audio is not None and not self.text_only and self.audio.is_playback_active()
            )
            if not playback_still_going:
                next_audio = (
                    AudioState.MUTED
                    if (self.audio is not None and self.audio.is_muted)
                    else AudioState.LISTENING
                )
                self._set_audio_state(next_audio)
                if self.controller.state not in {
                    TaskState.EXECUTING,
                    TaskState.VERIFYING,
                    TaskState.CANCELLED,
                }:
                    self.controller.set_state(
                        TaskState.MUTED if next_audio == AudioState.MUTED else TaskState.LISTENING
                    )

    async def _receive_loop(self, session: Any) -> None:
        """Continuously consume turns from session.receive() until stop or connection close."""
        while not self._stop_event.is_set():
            got_message = False
            async for message in session.receive():
                got_message = True
                if self._stop_event.is_set():
                    return
                await self._handle_server_message(message)
            if not got_message:
                return

    async def run_once(self) -> None:
        """Open a single Live session and run sender, receiver, and tool loops until exit."""
        errors = self.config.validate_for_live()
        if errors:
            raise ValueError(" ".join(errors))

        client = self._client_factory(self.config)
        sys_instruction = self.config.system_instruction
        if self.memory_manager is not None:
            try:
                prefs = await asyncio.to_thread(self.memory_manager.get_user_preferences)
                pref_bits = [
                    f"{k}={prefs[k]}"
                    for k in ("preferred_browser", "preferred_language", "preferred_save_location", "authorized_project_directory")
                    if prefs.get(k)
                ]
                if pref_bits:
                    sys_instruction = (
                        f"{sys_instruction}\n\nKnown authorized user preferences (apply when relevant, "
                        f"or use recall_information/get_task_history for specifics): {', '.join(pref_bits)}."
                    )
            except Exception:
                pass
        live_config = build_live_config(
            self.config,
            text_only=self.text_only,
            registry=self.registry,
            system_instruction_override=sys_instruction,
        )
        self._emit("status", f"Connecting to Gemini Live model '{self.config.model}'...")

        async with client.aio.live.connect(model=self.config.model, config=live_config) as session:
            self._session = session
            initial_state = (
                AudioState.MUTED
                if (self.audio is not None and self.audio.is_muted)
                else AudioState.LISTENING
            )
            self._set_audio_state(initial_state)
            self.controller.set_state(
                TaskState.MUTED if initial_state == AudioState.MUTED else TaskState.LISTENING
            )
            self._emit("status", "Connected to Gemini Live.")

            tasks = [
                asyncio.create_task(self._receive_loop(session), name="aurix-live-recv"),
                asyncio.create_task(self._tool_worker_loop(session), name="aurix-live-tools"),
            ]
            if self.audio is not None and not self.text_only:
                tasks.append(
                    asyncio.create_task(self._audio_sender_loop(session), name="aurix-live-send")
                )

            stop_waiter = asyncio.create_task(self._stop_event.wait(), name="aurix-stop-wait")
            try:
                done, pending = await asyncio.wait(
                    [*tasks, stop_waiter],
                    return_when=asyncio.FIRST_COMPLETED,
                )
                for task in done:
                    if task is not stop_waiter:
                        exc = task.exception()
                        if exc is not None:
                            raise exc
            finally:
                self._session = None
                for task in [*tasks, stop_waiter]:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, stop_waiter, return_exceptions=True)

    async def run(self) -> int:
        """Run the Live session with bounded reconnects and clean shutdown."""
        errors = self.config.validate_for_live()
        if errors:
            for err in errors:
                self._emit("error", err)
            return 1

        if self.audio is not None and not self.text_only:
            try:
                self.audio.start(asyncio.get_running_loop())
            except Exception as exc:
                self._emit("error", str(exc))
                return 1

        attempt = 0
        try:
            while not self._stop_event.is_set():
                try:
                    await self.run_once()
                    if self._closing or self._stop_event.is_set():
                        return 0
                    attempt += 1
                    if attempt > self.config.max_reconnect_attempts:
                        self._emit("error", "Live session closed by server; reconnect limit reached.")
                        return 1
                    self._emit(
                        "status",
                        f"Session closed; reconnecting ({attempt}/{self.config.max_reconnect_attempts})...",
                    )
                except asyncio.CancelledError:
                    return 0
                except Exception as exc:
                    safe_err = redact_secrets(str(exc), [self.config.api_key])
                    lower = safe_err.lower()
                    if any(
                        tok in lower
                        for tok in ("api_key", "unauthorized", "permission", "401", "403", "not found", "404")
                    ):
                        self._emit(
                            "error",
                            f"Live API configuration or model error (not retrying): {safe_err}",
                        )
                        return 1

                    attempt += 1
                    if attempt > self.config.max_reconnect_attempts or self._stop_event.is_set():
                        self._emit("error", f"Live connection failed: {safe_err}")
                        return 1
                    self._emit(
                        "status",
                        f"Connection interrupted ({safe_err}); retrying ({attempt}/{self.config.max_reconnect_attempts})...",
                    )
                    await asyncio.sleep(min(2.0 * attempt, 4.0))
            return 0
        finally:
            self.emergency_stop()
            if self.registry is not None:
                await self.registry.close()
            if self.audio is not None:
                self.audio.stop()
            self._set_audio_state(AudioState.IDLE)
            self.controller.set_state(TaskState.IDLE)
