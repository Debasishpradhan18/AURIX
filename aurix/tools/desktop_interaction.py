"""M4.4 & M4.5 — General-purpose Windows UI interaction and bounded Observe-Act-Verify loop."""

from __future__ import annotations

import asyncio
import ctypes
from ctypes import wintypes
import os
import time
from typing import Any, Callable

from aurix.actions import ActionResult
from aurix.security import PolicyError, sanitize_untrusted_text
from aurix.vision.analyzer import VisualAnalyzer
from aurix.vision.screen_capture import CaptureMode, ScreenCaptureEngine, ScreenPermissionError, ensure_dpi_awareness
from aurix.vision.ui_recognition import (
    UIElementInfo,
    UIRecognitionEngine,
    UITreeSnapshot,
    match_ui_element,
)


# Approved keyboard virtual-key codes for safe desktop shortcuts.
_VK_CODES: dict[str, int] = {
    "enter": 0x0D,
    "return": 0x0D,
    "tab": 0x09,
    "escape": 0x1B,
    "esc": 0x1B,
    "backspace": 0x08,
    "delete": 0x2E,
    "del": 0x2E,
    "space": 0x20,
    "left": 0x25,
    "up": 0x26,
    "right": 0x27,
    "down": 0x28,
    "home": 0x24,
    "end": 0x23,
    "page_up": 0x21,
    "page_down": 0x22,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "shift": 0x10,
    **{f"f{i}": 0x6F + i for i in range(1, 13)},
    **{ch: ord(ch.upper()) for ch in "abcdefghijklmnopqrstuvwxyz0123456789"},
}

_CALC_VK_CHAR_MAP: dict[str, int] = {
    **{str(d): 0x30 + d for d in range(10)},
    "*": 0x6A,   # VK_MULTIPLY
    "x": 0x6A,
    "+": 0x6B,   # VK_ADD
    "-": 0x6D,   # VK_SUBTRACT
    ".": 0x6E,   # VK_DECIMAL
    "/": 0x6F,   # VK_DIVIDE
    "=": 0x0D,   # VK_RETURN
    "\n": 0x0D,
}

_ALLOWED_SHORTCUTS: frozenset[str] = frozenset(
    {
        "enter",
        "tab",
        "escape",
        "backspace",
        "delete",
        "space",
        "left",
        "up",
        "right",
        "down",
        "home",
        "end",
        "page_up",
        "page_down",
        *(f"f{i}" for i in range(1, 13)),
        "ctrl+a",
        "ctrl+c",
        "ctrl+v",
        "ctrl+x",
        "ctrl+z",
        "ctrl+y",
        "ctrl+s",
        "ctrl+f",
        "ctrl+l",
        "ctrl+w",
        "ctrl+t",
        "ctrl+tab",
        "ctrl+enter",
        "shift+tab",
        "shift+enter",
        "alt+tab",
        "alt+f4",
    }
)

_CONFIRM_SHORTCUTS: frozenset[str] = frozenset({"alt+f4", "ctrl+enter"})
_SENSITIVE_TARGET_TERMS = (
    "send",
    "submit",
    "pay",
    "buy",
    "purchase",
    "checkout",
    "place order",
    "delete",
    "remove",
    "erase",
    "format",
    "uninstall",
    "confirm",
)

_INPUT_MOUSE = 0
_INPUT_KEYBOARD = 1
_MOUSEEVENTF_MOVE = 0x0001
_MOUSEEVENTF_LEFTDOWN = 0x0002
_MOUSEEVENTF_LEFTUP = 0x0004
_MOUSEEVENTF_RIGHTDOWN = 0x0008
_MOUSEEVENTF_RIGHTUP = 0x0010
_MOUSEEVENTF_WHEEL = 0x0800
_MOUSEEVENTF_VIRTUALDESK = 0x4000
_MOUSEEVENTF_ABSOLUTE = 0x8000
_KEYEVENTF_KEYUP = 0x0002
_KEYEVENTF_UNICODE = 0x0004


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.POINTER(ctypes.c_ulong)),
    ]


class _HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT), ("hi", _HARDWAREINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


def normalize_shortcut(shortcut: str) -> str:
    """Normalize and validate an approved keyboard shortcut."""
    raw = (shortcut or "").strip().lower().replace(" ", "")
    raw = raw.replace("control+", "ctrl+").replace("return", "enter").replace("esc", "escape").replace("del", "delete")
    if raw not in _ALLOWED_SHORTCUTS:
        raise PolicyError(
            "SHORTCUT_NOT_ALLOWED",
            f"Keyboard shortcut '{shortcut}' is not in the approved shortcut allowlist.",
        )
    return raw


class Win32InputBackend:
    """DPI-aware multi-monitor Windows SendInput mouse and keyboard driver."""

    def _to_abs_virtual_coords(self, x: int, y: int) -> tuple[int, int]:
        ensure_dpi_awareness()
        user32 = ctypes.windll.user32
        vx = int(user32.GetSystemMetrics(76))  # SM_XVIRTUALSCREEN
        vy = int(user32.GetSystemMetrics(77))  # SM_YVIRTUALSCREEN
        vw = max(1, int(user32.GetSystemMetrics(78)))  # SM_CXVIRTUALSCREEN
        vh = max(1, int(user32.GetSystemMetrics(79)))  # SM_CYVIRTUALSCREEN
        abs_x = max(0, min(65535, int(round(((x - vx) * 65535.0) / max(1, vw - 1)))))
        abs_y = max(0, min(65535, int(round(((y - vy) * 65535.0) / max(1, vh - 1)))))
        return abs_x, abs_y

    def _send(self, events: list[_INPUT]) -> None:
        if os.name != "nt" or not events:
            return
        arr = (_INPUT * len(events))(*events)
        sent = ctypes.windll.user32.SendInput(len(events), arr, ctypes.sizeof(_INPUT))
        if sent != len(events):
            raise OSError(f"SendInput sent {sent}/{len(events)} events")

    def move_mouse(self, x: int, y: int) -> None:
        ax, ay = self._to_abs_virtual_coords(x, y)
        ev = _INPUT(
            type=_INPUT_MOUSE,
            union=_INPUT_UNION(
                mi=_MOUSEINPUT(
                    dx=ax,
                    dy=ay,
                    mouseData=0,
                    dwFlags=_MOUSEEVENTF_MOVE | _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK,
                    time=0,
                    dwExtraInfo=None,
                )
            ),
        )
        self._send([ev])

    def click(self, x: int, y: int, *, button: str = "left", double: bool = False) -> None:
        self.move_mouse(x, y)
        ax, ay = self._to_abs_virtual_coords(x, y)
        down_flag = _MOUSEEVENTF_RIGHTDOWN if button == "right" else _MOUSEEVENTF_LEFTDOWN
        up_flag = _MOUSEEVENTF_RIGHTUP if button == "right" else _MOUSEEVENTF_LEFTUP
        base_flags = _MOUSEEVENTF_ABSOLUTE | _MOUSEEVENTF_VIRTUALDESK

        count = 2 if (double and button == "left") else 1
        for idx in range(count):
            self._send(
                [
                    _INPUT(type=_INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(ax, ay, 0, base_flags | down_flag, 0, None))),
                    _INPUT(type=_INPUT_MOUSE, union=_INPUT_UNION(mi=_MOUSEINPUT(ax, ay, 0, base_flags | up_flag, 0, None))),
                ]
            )
            if idx + 1 < count:
                time.sleep(0.05)

    def scroll(self, delta_y: int, x: int | None = None, y: int | None = None) -> None:
        if x is not None and y is not None:
            self.move_mouse(x, y)
        ev = _INPUT(
            type=_INPUT_MOUSE,
            union=_INPUT_UNION(
                mi=_MOUSEINPUT(
                    dx=0,
                    dy=0,
                    mouseData=ctypes.c_uint32(int(delta_y)).value,
                    dwFlags=_MOUSEEVENTF_WHEEL,
                    time=0,
                    dwExtraInfo=None,
                )
            ),
        )
        self._send([ev])

    def type_text(self, text: str, *, use_virtual_keys: bool = False) -> None:
        events: list[_INPUT] = []
        for ch in text:
            if use_virtual_keys and ch.lower() in _CALC_VK_CHAR_MAP:
                vk = _CALC_VK_CHAR_MAP[ch.lower()]
                events.append(_INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(vk, 0, 0, 0, None))))
                events.append(_INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(vk, 0, _KEYEVENTF_KEYUP, 0, None))))
                continue
            if ch == "\n":
                vk = _VK_CODES["enter"]
                events.append(_INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(vk, 0, 0, 0, None))))
                events.append(_INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(vk, 0, _KEYEVENTF_KEYUP, 0, None))))
                continue
            code_units = ch.encode("utf-16-le")
            for i in range(0, len(code_units), 2):
                unit = int.from_bytes(code_units[i : i + 2], "little")
                events.append(_INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(0, unit, _KEYEVENTF_UNICODE, 0, None))))
                events.append(_INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(0, unit, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, 0, None))))
        # Send in bounded batches to avoid overwhelming the input queue.
        for start in range(0, len(events), 64):
            self._send(events[start : start + 64])

    def press_shortcut(self, shortcut: str) -> None:
        norm = normalize_shortcut(shortcut)
        parts = norm.split("+")
        vks = [_VK_CODES[p] for p in parts]
        events: list[_INPUT] = []
        for vk in vks:
            events.append(_INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(vk, 0, 0, 0, None))))
        for vk in reversed(vks):
            events.append(_INPUT(type=_INPUT_KEYBOARD, union=_INPUT_UNION(ki=_KEYBDINPUT(vk, 0, _KEYEVENTF_KEYUP, 0, None))))
        self._send(events)


class DesktopInteractionController:
    """Combines screen capture, visual analysis, UIA recognition, and Win32 input with Observe-Act-Verify."""

    def __init__(
        self,
        capture_engine: ScreenCaptureEngine,
        visual_analyzer: VisualAnalyzer,
        ui_recognition: UIRecognitionEngine,
        *,
        input_backend: Any | None = None,
        window_focuser: Callable[[str], bool] | None = None,
        max_retries: int = 1,
        verify_delay_seconds: float = 0.25,
    ) -> None:
        self.capture = capture_engine
        self.analyzer = visual_analyzer
        self.ui = ui_recognition
        self.input = input_backend or Win32InputBackend()
        self._window_focuser = window_focuser
        self.max_retries = max(0, int(max_retries))
        self.verify_delay_seconds = max(0.05, float(verify_delay_seconds))

    async def inspect_screen(
        self,
        mode: CaptureMode = "active_window",
        question: str = "Describe what is currently on my screen, active app, buttons, dialogs, and any errors.",
        monitor_index: int = 1,
        confirmed: bool = False,
        save_to_disk: bool = False,
        *,
        action_id: str,
    ) -> ActionResult:
        """Capture screen on demand (with permission), analyze visually + via UIA, and return structured observations."""
        if not self.capture.has_permission(confirmed):
            return ActionResult(
                action_id=action_id,
                tool_name="inspect_screen",
                status="approval_required",
                ok=False,
                message=(
                    f"Permission required before capturing and analyzing '{mode}' on screen. "
                    "Ask the user for permission, then retry with confirmed=true."
                ),
                error_code="PERMISSION_REQUIRED",
            )

        try:
            screen = await asyncio.to_thread(
                self.capture.capture,
                mode,
                monitor_index=monitor_index,
                confirmed=confirmed,
                save_to_disk=save_to_disk,
            )
            uia_snap = await asyncio.to_thread(self.ui.inspect_active_window, max_elements=50)
            analysis = await self.analyzer.analyze(screen, question=question)
        except ScreenPermissionError as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="inspect_screen",
                status="approval_required",
                ok=False,
                message=str(exc),
                error_code="PERMISSION_REQUIRED",
            )
        except Exception as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="inspect_screen",
                status="failed",
                ok=False,
                message=f"Screen inspection failed: {exc}",
                error_code="SCREEN_ANALYSIS_FAILED",
            )

        evidence: dict[str, Any] = {
            "capture": {
                "mode": screen.mode,
                "width": screen.width,
                "height": screen.height,
                "window_title": screen.window_title,
                "process_name": screen.process_name,
                "in_memory_only": screen.saved_path is None,
            },
            "visual": analysis.to_dict(),
            "uia_elements_count": len(uia_snap.elements),
        }
        artifacts = [str(screen.saved_path)] if screen.saved_path else []
        return ActionResult(
            action_id=action_id,
            tool_name="inspect_screen",
            status="verified",
            ok=True,
            message=analysis.summary,
            evidence=evidence,
            artifact_paths=artifacts,
        )

    async def inspect_ui_elements(
        self,
        query: str = "",
        element_type: str = "",
        max_elements: int = 40,
        *,
        action_id: str,
    ) -> ActionResult:
        """Inspect accessible UI elements in the active window without sending a screenshot."""
        snap = await asyncio.to_thread(self.ui.inspect_active_window, max_elements=max(5, min(80, int(max_elements))))
        if not snap.uia_available and not snap.elements:
            return ActionResult(
                action_id=action_id,
                tool_name="inspect_ui_elements",
                status="failed",
                ok=False,
                message=snap.error or "Windows UI Automation could not inspect the active window.",
                error_code="UIA_UNAVAILABLE",
            )

        elements = list(snap.elements)
        if query.strip() or element_type.strip():
            _, matches = match_ui_element(
                query.strip() or "",
                elements,
                element_type=element_type.strip() or None,
            )
            if query.strip():
                elements = matches
            elif element_type.strip():
                wt = element_type.strip().lower()
                elements = [el for el in elements if el.control_type == wt]

        return ActionResult(
            action_id=action_id,
            tool_name="inspect_ui_elements",
            status="verified",
            ok=True,
            message=f"Inspected '{snap.window_title or 'active window'}': found {len(elements)} UI elements.",
            evidence={
                "window_title": snap.window_title,
                "elements": [el.to_dict() for el in elements[:30]],
            },
        )

    def _check_sensitive_interaction(
        self,
        action: str,
        target: str,
        shortcut: str,
        confirmed: bool,
    ) -> str | None:
        if confirmed:
            return None
        if action == "shortcut" and shortcut:
            norm = normalize_shortcut(shortcut)
            if norm in _CONFIRM_SHORTCUTS:
                return f"Confirmation required before pressing shortcut '{norm}'."
        if action in {"click", "double_click", "select"} and target:
            tl = target.lower()
            if any(term in tl for term in _SENSITIVE_TARGET_TERMS):
                return f"Confirmation required before '{action}' on sensitive target '{target}'."
        return None

    async def interact_ui(
        self,
        action: str,
        target: str = "",
        value: str = "",
        x: int | None = None,
        y: int | None = None,
        expected_window: str = "",
        shortcut: str = "",
        button: str = "left",
        delta_y: int = -300,
        confirmed: bool = False,
        *,
        action_id: str,
    ) -> ActionResult:
        """Execute a general-purpose desktop UI action using bounded Observe-Act-Verify."""
        act = action.strip().lower()
        try:
            if act == "shortcut":
                shortcut = normalize_shortcut(shortcut or value or target)
        except PolicyError as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="interact_ui",
                status="failed",
                ok=False,
                message=exc.message,
                error_code=exc.error_code,
            )

        confirm_msg = self._check_sensitive_interaction(act, target, shortcut, confirmed)
        if confirm_msg is not None:
            return ActionResult(
                action_id=action_id,
                tool_name="interact_ui",
                status="approval_required",
                ok=False,
                message=f"{confirm_msg} Ask the user to confirm, then retry with confirmed=true.",
                error_code="CONFIRMATION_REQUIRED",
            )

        # Observe active window before acting; if expected_window is not focused yet, try focusing it.
        pre_snap = await asyncio.to_thread(self.ui.inspect_active_window, max_elements=60)
        if expected_window.strip():
            exp_l = expected_window.strip().lower()
            win_l = pre_snap.window_title.lower()
            if pre_snap.uia_available and win_l and exp_l not in win_l:
                focused = False
                if self._window_focuser is not None:
                    try:
                        focused = bool(await asyncio.to_thread(self._window_focuser, expected_window.strip()))
                    except Exception:
                        focused = False
                if focused:
                    await asyncio.sleep(0.15)
                    pre_snap = await asyncio.to_thread(self.ui.inspect_active_window, max_elements=60)
                    win_l = pre_snap.window_title.lower()
                if pre_snap.uia_available and win_l and exp_l not in win_l:
                    return ActionResult(
                        action_id=action_id,
                        tool_name="interact_ui",
                        status="failed",
                        ok=False,
                        message=(
                            f"Active window '{pre_snap.window_title}' does not match expected window "
                            f"'{expected_window}'. Focus the target window before interacting."
                        ),
                        evidence={"active_window": pre_snap.window_title},
                        error_code="WINDOW_MISMATCH",
                    )

        # Non-element actions: shortcut, scroll, direct type (into focused field), move.
        if act in {"shortcut", "scroll"} or (act == "type" and not target.strip() and x is None):
            return await self._execute_direct_input_and_verify(
                act=act,
                value=value,
                shortcut=shortcut,
                delta_y=delta_y,
                x=x,
                y=y,
                pre_snap=pre_snap,
                action_id=action_id,
            )

        # Element-targeted actions: click, double_click, right_click, type (into target), select, move.
        attempts = 0
        max_attempts = 1 + (self.max_retries if act in {"click", "select", "move"} else 0)
        last_reason = ""

        while attempts < max_attempts:
            attempts += 1
            await asyncio.sleep(0)  # Yield to allow cancellation check.

            matched_el: UIElementInfo | None = None
            target_coords: tuple[int, int] | None = (int(x), int(y)) if (x is not None and y is not None) else None

            if target.strip():
                screen_for_fallback = None
                if self.capture.has_permission(confirmed):
                    try:
                        screen_for_fallback = await asyncio.to_thread(
                            self.capture.capture,
                            "active_window",
                            confirmed=confirmed,
                            save_to_disk=False,
                        )
                    except Exception:
                        screen_for_fallback = None

                matched_el, _, _, _ = await self.ui.find_element(
                    target.strip(),
                    snapshot=pre_snap if attempts == 1 else None,
                    screen=screen_for_fallback,
                )
                if matched_el is not None:
                    target_coords = (matched_el.center_x, matched_el.center_y)

            if matched_el is None and target_coords is None:
                return ActionResult(
                    action_id=action_id,
                    tool_name="interact_ui",
                    status="failed",
                    ok=False,
                    message=(
                        f"Could not locate UI element '{target}' in active window "
                        f"'{pre_snap.window_title or 'unknown'}'."
                    ),
                    evidence={"window_title": pre_snap.window_title, "attempts": attempts},
                    error_code="ELEMENT_NOT_FOUND",
                )

            if matched_el is not None and matched_el.is_password and act == "read":
                return ActionResult(
                    action_id=action_id,
                    tool_name="interact_ui",
                    status="failed",
                    ok=False,
                    message="Refused to read sensitive password field.",
                    error_code="PRIVACY_BLOCKED",
                )

            method_used = ""
            if matched_el is not None and matched_el.source == "uia":
                sem_ok, sem_msg = await asyncio.to_thread(
                    self.ui.uia.perform_semantic_action,
                    matched_el,
                    "click" if act in {"click", "select"} else act,
                    value,
                )
                if sem_ok:
                    method_used = f"uia_semantic ({sem_msg})"

            if not method_used:
                if target_coords is None:
                    last_reason = "No coordinates available for fallback input."
                    continue
                tx, ty = target_coords
                if act == "move":
                    await asyncio.to_thread(self.input.move_mouse, tx, ty)
                    method_used = f"mouse_move ({tx},{ty})"
                elif act in {"click", "select"}:
                    await asyncio.to_thread(self.input.click, tx, ty, button=button, double=False)
                    method_used = f"mouse_click ({tx},{ty})"
                elif act == "double_click":
                    await asyncio.to_thread(self.input.click, tx, ty, button="left", double=True)
                    method_used = f"mouse_double_click ({tx},{ty})"
                elif act == "right_click":
                    await asyncio.to_thread(self.input.click, tx, ty, button="right", double=False)
                    method_used = f"mouse_right_click ({tx},{ty})"
                elif act == "type":
                    await asyncio.to_thread(self.input.click, tx, ty, button="left", double=False)
                    await asyncio.sleep(0.08)
                    await asyncio.to_thread(self.input.type_text, value)
                    method_used = f"click_and_type ({tx},{ty})"
                else:
                    return ActionResult(
                        action_id=action_id,
                        tool_name="interact_ui",
                        status="failed",
                        ok=False,
                        message=f"Unsupported interact_ui action '{act}'.",
                        error_code="INVALID_ARGUMENT",
                    )

            await asyncio.sleep(self.verify_delay_seconds)
            post_snap = await asyncio.to_thread(self.ui.inspect_active_window, max_elements=60)
            verified, verify_note = self._verify_transition(
                act=act,
                target=target,
                value=value,
                matched_el=matched_el,
                pre_snap=pre_snap,
                post_snap=post_snap,
            )
            if verified:
                return ActionResult(
                    action_id=action_id,
                    tool_name="interact_ui",
                    status="verified",
                    ok=True,
                    message=f"Completed '{act}' via {method_used}. {verify_note}".strip(),
                    evidence={
                        "action": act,
                        "method": method_used,
                        "attempts": attempts,
                        "window_title": post_snap.window_title or pre_snap.window_title,
                        "verification": verify_note,
                    },
                )
            last_reason = verify_note

        return ActionResult(
            action_id=action_id,
            tool_name="interact_ui",
            status="unverified",
            ok=True,
            message=(
                f"Executed '{act}' on '{target or target_coords}' ({attempts} attempt(s)), "
                f"but UI change could not be independently verified ({last_reason})."
            ),
            evidence={
                "action": act,
                "attempts": attempts,
                "window_title": pre_snap.window_title,
            },
        )

    async def _execute_direct_input_and_verify(
        self,
        *,
        act: str,
        value: str,
        shortcut: str,
        delta_y: int,
        x: int | None,
        y: int | None,
        pre_snap: UITreeSnapshot,
        action_id: str,
    ) -> ActionResult:
        if act == "shortcut":
            await asyncio.to_thread(self.input.press_shortcut, shortcut)
            desc = f"shortcut '{shortcut}'"
        elif act == "scroll":
            await asyncio.to_thread(self.input.scroll, int(delta_y), x, y)
            desc = f"scroll delta={delta_y}"
        elif act == "type":
            if not value:
                return ActionResult(
                    action_id=action_id,
                    tool_name="interact_ui",
                    status="failed",
                    ok=False,
                    message="interact_ui action 'type' requires non-empty 'value'.",
                    error_code="INVALID_ARGUMENT",
                )
            is_calc = "calculator" in pre_snap.window_title.lower()
            try:
                await asyncio.to_thread(self.input.type_text, value, use_virtual_keys=is_calc)
            except TypeError:
                await asyncio.to_thread(self.input.type_text, value)
            desc = f"typed {len(value)} character(s)"
        else:
            return ActionResult(
                action_id=action_id,
                tool_name="interact_ui",
                status="failed",
                ok=False,
                message=f"Unsupported action '{act}'.",
                error_code="INVALID_ARGUMENT",
            )

        await asyncio.sleep(self.verify_delay_seconds)
        post_snap = await asyncio.to_thread(self.ui.inspect_active_window, max_elements=60)
        verified, verify_note, changes = self._verify_transition_with_changes(
            act=act,
            target="",
            value=value,
            matched_el=None,
            pre_snap=pre_snap,
            post_snap=post_snap,
        )
        return ActionResult(
            action_id=action_id,
            tool_name="interact_ui",
            status="verified" if verified else "unverified",
            ok=True,
            message=f"Executed {desc}. {verify_note}".strip(),
            evidence={
                "action": act,
                "window_title": post_snap.window_title or pre_snap.window_title,
                "verification": verify_note,
                "observed_changes": changes,
            },
        )

    def _verify_transition(
        self,
        *,
        act: str,
        target: str,
        value: str,
        matched_el: UIElementInfo | None,
        pre_snap: UITreeSnapshot,
        post_snap: UITreeSnapshot,
    ) -> tuple[bool, str]:
        verified, note, _changes = self._verify_transition_with_changes(
            act=act,
            target=target,
            value=value,
            matched_el=matched_el,
            pre_snap=pre_snap,
            post_snap=post_snap,
        )
        return verified, note

    def _verify_transition_with_changes(
        self,
        *,
        act: str,
        target: str,
        value: str,
        matched_el: UIElementInfo | None,
        pre_snap: UITreeSnapshot,
        post_snap: UITreeSnapshot,
    ) -> tuple[bool, str, list[str]]:
        """Compare pre/post UIA state and extract human-readable observed element changes."""
        if act == "move":
            return True, "Cursor moved.", []
        if not post_snap.uia_available and not post_snap.elements:
            return False, "UIA unavailable for post-action verification.", []

        pre_items = {
            (e.automation_id, e.control_type, e.rect.left, e.rect.top): (e.name, e.value_preview)
            for e in pre_snap.elements
        }
        changes: list[str] = []
        for e in post_snap.elements:
            key = (e.automation_id, e.control_type, e.rect.left, e.rect.top)
            old = pre_items.get(key)
            cur = (e.name, e.value_preview)
            if old != cur:
                label = (e.value_preview or e.name).replace("[UNTRUSTED_DATA] ", "").strip()
                if label and label not in changes:
                    changes.append(label)
                if len(changes) >= 5:
                    break

        if post_snap.window_title != pre_snap.window_title:
            return True, f"Window changed to '{post_snap.window_title}'.", changes

        if act == "type" and value:
            snippet = value.strip()[:20].lower()
            for el in post_snap.elements:
                if snippet and snippet in el.value_preview.lower():
                    return True, "Confirmed typed text in UI input field.", changes

        if matched_el is not None and matched_el.source == "uia" and target.strip():
            still_there, _ = match_ui_element(target, post_snap.elements)
            if still_there is None:
                return True, f"Target '{target}' closed or navigated away.", changes

        pre_sig = [(e.name, e.control_type, e.rect.left, e.rect.top, e.value_preview) for e in pre_snap.elements]
        post_sig = [(e.name, e.control_type, e.rect.left, e.rect.top, e.value_preview) for e in post_snap.elements]
        if pre_sig != post_sig:
            summary = f" Observed UI updates: {'; '.join(changes)}." if changes else ""
            return True, f"Observed UI element state/layout update.{summary}", changes

        return False, "No observable UIA change detected.", []
