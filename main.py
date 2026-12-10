"""CLI entry point for AURIX voice and text-fallback desktop agent."""

from __future__ import annotations

import argparse
import asyncio
import sys

from aurix.actions import ActionExecutor
from aurix.audio import AudioIO, list_audio_devices
from aurix.config import AurixConfig
from aurix.controller import TaskController
from aurix.live import LiveEvent, LiveSessionManager
from aurix.memory.task_context import TaskContextManager
from aurix.orchestrator.engine import OrchestrationEngine
from aurix.orchestrator.state import ProgressUpdate
from aurix.planner.intent import IntentAnalyzer
from aurix.planner.planner import TaskPlanner
from aurix.tools.builtin import (
    attach_orchestrator_tools,
    attach_recovery_tools,
    attach_workflow_tools,
    create_default_registry,
)


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="aurix",
        description="AURIX — Voice-first Windows desktop agent (M3 Execution Engine).",
    )
    parser.add_argument(
        "--text-only",
        action="store_true",
        help="Disable microphone/speaker streaming and interact via terminal text.",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate configuration and local workspace without connecting to Gemini Live.",
    )
    parser.add_argument(
        "--gui",
        action="store_true",
        help="Launch the M8 futuristic PySide6 desktop application.",
    )
    parser.add_argument(
        "--minimized",
        action="store_true",
        help="Start the desktop GUI minimized to the Windows system tray.",
    )
    parser.add_argument(
        "--list-devices",
        action="store_true",
        help="List available Windows microphone and speaker devices and exit.",
    )
    parser.add_argument(
        "--input-device",
        default=None,
        help="Override microphone device index or name substring.",
    )
    parser.add_argument(
        "--output-device",
        default=None,
        help="Override speaker device index or name substring.",
    )
    parser.add_argument(
        "--duplex",
        choices=("half_duplex", "auto", "full_duplex"),
        default=None,
        help=(
            "Audio duplex mode: half_duplex (pause mic while speaking), "
            "auto (AEC+VAD+NS with half-duplex fallback), or full_duplex (AEC+VAD+NS)."
        ),
    )
    parser.add_argument(
        "--browser",
        choices=("auto", "chrome", "edge", "brave", "chromium"),
        default=None,
        help="Preferred browser for web and YouTube automation.",
    )
    parser.add_argument(
        "--verbose-states",
        action="store_true",
        help="Print all low-level audio state transitions (SPEAKING/THINKING/LISTENING).",
    )
    return parser.parse_args(argv)


class _ConsolePrinter:
    """Formats streaming assistant text, transcripts, tools, and privacy notices cleanly."""

    def __init__(self, *, verbose_states: bool = False) -> None:
        self.verbose_states = verbose_states
        self._in_assistant_stream = False

    def _end_assistant_stream(self) -> None:
        if self._in_assistant_stream:
            print("", flush=True)
            self._in_assistant_stream = False

    def __call__(self, event: LiveEvent) -> None:
        if event.kind == "assistant_text":
            if not self._in_assistant_stream:
                print("\n[AURIX]: ", end="", flush=True)
                self._in_assistant_stream = True
            print(event.message, end="", flush=True)
            return

        if event.kind == "audio_state":
            important = event.message in {"MUTED", "INTERRUPTED", "IDLE"}
            if self.verbose_states or important:
                self._end_assistant_stream()
                print(f"[State]: {event.message}", flush=True)
            return

        self._end_assistant_stream()
        if event.kind == "user_transcript":
            print(f"[You]: {event.message}", flush=True)
        elif event.kind == "tool":
            print(f"[Tool]: {event.message}", flush=True)
        elif event.kind == "tool_result":
            print(f"[Result]: {event.message}", flush=True)
        elif event.kind == "error":
            print(f"[Error]: {event.message}", file=sys.stderr, flush=True)
        else:
            print(f"[AURIX]: {event.message}", flush=True)


def _print_devices() -> int:
    devices = list_audio_devices()
    if not devices:
        print("No audio devices available (or sounddevice is not installed).")
        return 1
    print("Available audio devices:")
    for dev in devices:
        role = []
        if dev.max_input_channels > 0:
            role.append(f"in={dev.max_input_channels}")
        if dev.max_output_channels > 0:
            role.append(f"out={dev.max_output_channels}")
        role_str = ", ".join(role) or "no channels"
        print(f"  [{dev.index}] {dev.name} ({dev.hostapi_name}) [{role_str}]")
    return 0


async def _console_command_loop(
    manager: LiveSessionManager,
    controller: TaskController,
) -> None:
    """Read local control commands (/mute, /unmute, /stop, /status, /quit) and text input."""
    loop = asyncio.get_running_loop()
    while True:
        try:
            line = await loop.run_in_executor(None, sys.stdin.readline)
        except (EOFError, asyncio.CancelledError):
            break
        if not line:
            await asyncio.sleep(0.25)
            continue

        cmd = line.strip()
        lower = cmd.lower()
        if lower in {"/quit", "/exit", "quit", "exit"}:
            manager.request_shutdown()
            break
        if lower in {"/mute", "mute"}:
            manager.mute()
            continue
        if lower in {"/unmute", "unmute"}:
            manager.unmute()
            continue
        if lower in {"/stop", "stop"}:
            manager.emergency_stop()
            continue
        if lower in {"/status", "status"}:
            muted = manager.audio.is_muted if manager.audio else True
            erle = f"{manager.audio.dsp.aec.erle_db:.1f}dB" if manager.audio else "n/a"
            tool_count = len(manager.registry.tool_names) if manager.registry else 0
            print(
                f"\n[Status] audio={manager.audio_state.value} task={controller.state.value} "
                f"duplex={manager.config.duplex_mode} muted={muted} aec_erle={erle} "
                f"tools={tool_count} history={len(controller.history)}",
                flush=True,
            )
            continue
        if cmd:
            await manager.send_text(cmd)


async def _run_async(args: argparse.Namespace) -> int:
    if args.list_devices:
        return _print_devices()

    config = AurixConfig.from_env()
    if args.input_device is not None:
        config.input_device = args.input_device
    if args.output_device is not None:
        config.output_device = args.output_device
    if args.duplex is not None:
        config.duplex_mode = args.duplex
    if args.browser is not None:
        config.browser_preference = args.browser

    executor = ActionExecutor(workspace_dir=config.workspace_dir)
    manager_ref: dict[str, LiveSessionManager] = {}

    def _on_media_change(playing: bool) -> None:
        mgr = manager_ref.get("manager")
        if mgr is not None:
            mgr.notify_media_playback(playing)

    def _on_screen_notice(notice: str) -> None:
        print(f"\n[Privacy]: {notice}", flush=True)

    registry = create_default_registry(
        config,
        action_executor=executor,
        on_media_state_change=_on_media_change,
        on_screen_notice=_on_screen_notice,
    )

    controller = TaskController(
        executor=executor,
        registry=registry,
        tool_timeout_seconds=config.tool_timeout_seconds,
    )

    def _on_progress(update: ProgressUpdate) -> None:
        print(f"\n[Progress | {update.state.value}]: {update.message}", flush=True)

    memory_mgr = getattr(registry, "memory_manager", None)
    orchestrator = OrchestrationEngine(
        registry=registry,
        controller=controller,
        intent_analyzer=IntentAnalyzer(config=config),
        planner=TaskPlanner(registry, config=config),
        context=TaskContextManager(secrets_to_redact=(config.api_key,) if config.api_key else ()),
        memory_manager=memory_mgr,
        on_progress=_on_progress,
    )
    attach_orchestrator_tools(registry, orchestrator)

    def _on_wf_indicator(indicator: str) -> None:
        print(f"\n{indicator}", flush=True)

    wf_db_path = memory_mgr.db_path if memory_mgr is not None else config.memory_db_path
    attach_workflow_tools(
        registry,
        orchestrator,
        db_path=wf_db_path,
        workspace_dir=config.workspace_dir,
        allowed_dirs=tuple(config.allowed_dirs),
        memory_manager=memory_mgr,
        secrets_to_redact=(config.api_key,) if config.api_key else (),
        on_indicator=_on_wf_indicator,
    )
    attach_recovery_tools(
        registry,
        orchestrator,
        db_path=wf_db_path,
        workspace_dir=config.workspace_dir,
        allowed_dirs=tuple(config.allowed_dirs),
        secrets_to_redact=(config.api_key,) if config.api_key else (),
    )

    if args.check:
        errors = config.validate_for_live()
        summary = config.safe_summary()
        summary["registered_tools"] = list(registry.tool_names)
        print("AURIX configuration summary:", summary)
        if errors:
            for err in errors:
                print(f"[Config Error]: {err}", file=sys.stderr)
            await registry.close()
            return 1
        print("Configuration looks valid.")
        await registry.close()
        return 0

    audio = (
        None
        if args.text_only
        else AudioIO(
            input_sample_rate=config.input_sample_rate,
            output_sample_rate=config.output_sample_rate,
            channels=config.channels,
            chunk_frames=config.audio_chunk_frames,
            max_input_chunks=config.max_input_queue_chunks,
            max_playback_chunks=config.max_playback_chunks,
            input_device=config.input_device or None,
            output_device=config.output_device or None,
            duplex_mode=config.duplex_mode,
            speech_hold_ms=config.speech_hold_ms,
            vad_aggressiveness=config.vad_aggressiveness,
            aec_filter_taps=config.aec_filter_taps,
            aec_max_delay_ms=config.aec_max_delay_ms,
            noise_suppression=config.noise_suppression,
        )
    )
    manager = LiveSessionManager(
        config=config,
        controller=controller,
        audio=audio,
        registry=registry,
        orchestrator=orchestrator,
        memory_manager=memory_mgr,
        text_only=args.text_only,
        on_event=_ConsolePrinter(verbose_states=bool(args.verbose_states)),
    )
    manager_ref["manager"] = manager

    print(f"AURIX M9 starting with {len(registry.tool_names)} registered tools.")
    if not args.text_only:
        print(
            f"Audio mode: {config.duplex_mode} | Browser: {config.browser_preference} | "
            f"Mic: {config.input_device or 'default'} | Speaker: {config.output_device or 'default'}"
        )
        print(
            "Notice: When unmuted, detected speech audio is streamed to Google Gemini Live API "
            "(standard API charges may apply). Raw audio and transcripts are not saved to disk."
        )
    print("Local commands: /mute, /unmute, /stop, /status, /quit (or type text directly).")

    session_task = asyncio.create_task(manager.run(), name="aurix-session")
    console_task = asyncio.create_task(
        _console_command_loop(manager, controller),
        name="aurix-console",
    )
    open_app_spec = registry.get("open_app")
    warmup_task: asyncio.Task[object] | None = None
    if open_app_spec is not None and open_app_spec.handler is not None:
        bound_self = getattr(open_app_spec.handler, "__self__", None)
        if bound_self is not None and hasattr(bound_self, "warm_cache"):
            warmup_task = asyncio.create_task(
                asyncio.to_thread(bound_self.warm_cache),
                name="aurix-app-cache-warmup",
            )
    try:
        done, _ = await asyncio.wait(
            [session_task, console_task],
            return_when=asyncio.FIRST_COMPLETED,
        )
        if console_task in done and not session_task.done():
            manager.request_shutdown()
            return await session_task
        return session_task.result() if session_task.done() else 0
    finally:
        manager.request_shutdown()
        pending_tasks = [console_task, session_task]
        if warmup_task is not None:
            pending_tasks.append(warmup_task)
        for task in pending_tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*pending_tasks, return_exceptions=True)


def main(argv: list[str] | None = None) -> int:
    """Synchronous CLI wrapper with clean Ctrl+C shutdown."""
    args = _parse_args(argv)
    if args.gui:
        from aurix.ui.app import launch_desktop_app

        return launch_desktop_app(minimized=bool(args.minimized))
    try:
        return asyncio.run(_run_async(args))
    except KeyboardInterrupt:
        print("\n[AURIX]: Interrupted; shutting down cleanly.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
