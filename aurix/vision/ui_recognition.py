"""M4.3 — Windows UI Automation (UIA) recognition with semantic matching and visual fallback."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field
from difflib import SequenceMatcher
import os
import re
from typing import Any, Callable

try:
    import uiautomation as auto
except ImportError:  # pragma: no cover - optional fallback
    auto = None  # type: ignore[assignment]

from aurix.security import sanitize_untrusted_text
from aurix.vision.analyzer import VisualAnalysisResult, VisualAnalyzer
from aurix.vision.screen_capture import CaptureRect, CapturedScreen


_CONTROL_TYPE_MAP: dict[str, str] = {
    "ButtonControl": "button",
    "SplitButtonControl": "button",
    "EditControl": "input",
    "DocumentControl": "input",
    "ComboBoxControl": "input",
    "CheckBoxControl": "checkbox",
    "RadioButtonControl": "checkbox",
    "MenuControl": "menu",
    "MenuBarControl": "menu",
    "MenuItemControl": "menuitem",
    "ListControl": "list",
    "ListItemControl": "listitem",
    "TreeControl": "list",
    "TreeItemControl": "listitem",
    "TabControl": "tab",
    "TabItemControl": "tab",
    "HyperlinkControl": "link",
    "TextControl": "text",
    "WindowControl": "window",
    "PaneControl": "pane",
}

_SENSITIVE_FIELD_HINTS = ("password", "passcode", "passwd", "pin", "otp", "secret", "api key", "token")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _norm_text(text: str) -> str:
    return " ".join(_NON_ALNUM.sub(" ", (text or "").strip().lower()).split())


def _is_sensitive_field(name: str, automation_id: str, is_password: bool) -> bool:
    if is_password:
        return True
    combined = f"{name} {automation_id}".lower()
    return any(hint in combined for hint in _SENSITIVE_FIELD_HINTS)


@dataclass(frozen=True, slots=True)
class UIElementInfo:
    """Normalized interface element from Windows UI Automation or visual fallback."""

    name: str
    control_type: str
    raw_control_type: str
    automation_id: str
    rect: CaptureRect
    enabled: bool
    is_password: bool
    supported_actions: tuple[str, ...]
    source: str = "uia"
    confidence: float = 1.0
    value_preview: str = ""

    @property
    def center_x(self) -> int:
        return self.rect.left + self.rect.width // 2

    @property
    def center_y(self) -> int:
        return self.rect.top + self.rect.height // 2

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.control_type,
            "raw_type": self.raw_control_type,
            "automation_id": self.automation_id,
            "rect": self.rect.to_mss_dict(),
            "center": [self.center_x, self.center_y],
            "enabled": self.enabled,
            "is_password": self.is_password,
            "supported_actions": list(self.supported_actions),
            "source": self.source,
            "confidence": self.confidence,
            "value_preview": self.value_preview,
        }


@dataclass(slots=True)
class UITreeSnapshot:
    """Bounded UIA snapshot of the active or target window."""

    window_title: str
    window_rect: CaptureRect | None
    elements: tuple[UIElementInfo, ...] = ()
    uia_available: bool = True
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "window_title": self.window_title,
            "window_rect": self.window_rect.to_mss_dict() if self.window_rect else None,
            "uia_available": self.uia_available,
            "error": self.error,
            "element_count": len(self.elements),
            "elements": [el.to_dict() for el in self.elements[:40]],
        }


class Win32UIABackend:
    """Windows UI Automation tree reader and semantic pattern executor."""

    def _detect_supported_actions(self, ctrl: Any) -> tuple[str, ...]:
        if auto is None:
            return ()
        actions: list[str] = []
        pattern_checks = (
            ("invoke", auto.PatternId.InvokePattern),
            ("set_value", auto.PatternId.ValuePattern),
            ("toggle", auto.PatternId.TogglePattern),
            ("select", auto.PatternId.SelectionItemPattern),
            ("expand_collapse", auto.PatternId.ExpandCollapsePattern),
            ("scroll", auto.PatternId.ScrollPattern),
        )
        for action_name, pat_id in pattern_checks:
            try:
                if ctrl.GetPattern(pat_id) is not None:
                    actions.append(action_name)
            except Exception:
                continue
        if not actions:
            actions.append("click")
        return tuple(actions)

    def _extract_rect(self, ctrl: Any) -> CaptureRect | None:
        try:
            br = ctrl.BoundingRectangle
            w = int(br.right - br.left)
            h = int(br.bottom - br.top)
            if w <= 0 or h <= 0:
                return None
            return CaptureRect(int(br.left), int(br.top), w, h)
        except Exception:
            return None

    def inspect_window(
        self,
        *,
        hwnd: int | None = None,
        max_elements: int = 80,
        max_depth: int = 6,
        max_visited: int = 400,
    ) -> UITreeSnapshot:
        """Traverse visible UIA controls for foreground or `hwnd` window."""
        if auto is None or os.name != "nt":
            return UITreeSnapshot(
                window_title="",
                window_rect=None,
                elements=(),
                uia_available=False,
                error="uiautomation is unavailable on this platform.",
            )

        try:
            with auto.UIAutomationInitializerInThread():
                root = auto.ControlFromHandle(hwnd) if hwnd else auto.GetForegroundControl()
                if root is None:
                    return UITreeSnapshot(
                        window_title="",
                        window_rect=None,
                        elements=(),
                        uia_available=True,
                        error="No foreground window found.",
                    )

                win_title = sanitize_untrusted_text(str(getattr(root, "Name", "") or ""), max_chars=160)
                win_rect = self._extract_rect(root)

                elements: list[UIElementInfo] = []
                queue: deque[tuple[Any, int]] = deque([(root, 0)])
                visited = 0

                while queue and len(elements) < max_elements and visited < max_visited:
                    ctrl, depth = queue.popleft()
                    visited += 1

                    try:
                        is_offscreen = bool(getattr(ctrl, "IsOffscreen", False))
                        if is_offscreen and depth > 0:
                            continue
                    except Exception:
                        pass

                    raw_type = str(getattr(ctrl, "ControlTypeName", "") or "CustomControl")
                    sem_type = _CONTROL_TYPE_MAP.get(raw_type, "other")
                    raw_name = str(getattr(ctrl, "Name", "") or "").strip()
                    auto_id = str(getattr(ctrl, "AutomationId", "") or "").strip()
                    try:
                        is_pwd = bool(getattr(ctrl, "IsPassword", False))
                    except Exception:
                        is_pwd = False
                    sensitive = _is_sensitive_field(raw_name, auto_id, is_pwd)
                    rect = self._extract_rect(ctrl)

                    if depth > 0 and rect is not None and (raw_name or auto_id or sem_type in {"button", "input", "checkbox", "menuitem", "listitem", "tab", "link"}):
                        actions = self._detect_supported_actions(ctrl)
                        value_preview = ""
                        if sensitive:
                            value_preview = "[REDACTED_SECRET]"
                        elif "set_value" in actions:
                            try:
                                val_pat = ctrl.GetPattern(auto.PatternId.ValuePattern)
                                if val_pat is not None:
                                    raw_val = str(getattr(val_pat, "Value", "") or "")
                                    if raw_val:
                                        value_preview = sanitize_untrusted_text(raw_val, max_chars=80)
                            except Exception:
                                pass

                        elements.append(
                            UIElementInfo(
                                name=sanitize_untrusted_text(raw_name, max_chars=120) if raw_name else "",
                                control_type=sem_type,
                                raw_control_type=raw_type,
                                automation_id=auto_id[:80],
                                rect=rect,
                                enabled=bool(getattr(ctrl, "IsEnabled", True)),
                                is_password=sensitive,
                                supported_actions=actions,
                                source="uia",
                                confidence=1.0,
                                value_preview=value_preview,
                            )
                        )

                    if depth < max_depth:
                        try:
                            for child in ctrl.GetChildren():
                                queue.append((child, depth + 1))
                        except Exception:
                            continue

                return UITreeSnapshot(
                    window_title=win_title,
                    window_rect=win_rect,
                    elements=tuple(elements),
                    uia_available=True,
                )
        except Exception as exc:
            return UITreeSnapshot(
                window_title="",
                window_rect=None,
                elements=(),
                uia_available=False,
                error=f"UIA inspection unavailable: {exc}",
            )

    def perform_semantic_action(
        self,
        element: UIElementInfo,
        action: str,
        value: str = "",
        *,
        hwnd: int | None = None,
    ) -> tuple[bool, str]:
        """Attempt semantic UIA pattern execution (Invoke/Value/Toggle/Select) before coordinate fallback."""
        if auto is None or os.name != "nt":
            return False, "UIA unavailable"
        if element.is_password and action == "read":
            return False, "Reading password fields is blocked."

        try:
            with auto.UIAutomationInitializerInThread():
                root = auto.ControlFromHandle(hwnd) if hwnd else auto.GetForegroundControl()
                if root is None:
                    return False, "No active window"

                # Re-locate matching live control by automation_id + rect + name.
                target_ctrl = self._locate_live_control(root, element)
                if target_ctrl is None:
                    return False, "Control not found in live UIA tree"

                act = action.lower()
                if act in {"click", "invoke"}:
                    inv = target_ctrl.GetPattern(auto.PatternId.InvokePattern)
                    if inv is not None:
                        inv.Invoke()
                        return True, "Invoked via UIA InvokePattern"
                    sel = target_ctrl.GetPattern(auto.PatternId.SelectionItemPattern)
                    if sel is not None:
                        sel.Select()
                        return True, "Selected via UIA SelectionItemPattern"
                    tog = target_ctrl.GetPattern(auto.PatternId.TogglePattern)
                    if tog is not None:
                        tog.Toggle()
                        return True, "Toggled via UIA TogglePattern"
                    exp = target_ctrl.GetPattern(auto.PatternId.ExpandCollapsePattern)
                    if exp is not None:
                        exp.Expand()
                        return True, "Expanded via UIA ExpandCollapsePattern"
                    return False, "No invoke/select/toggle pattern on control"

                if act == "type":
                    target_ctrl.SetFocus()
                    val_pat = target_ctrl.GetPattern(auto.PatternId.ValuePattern)
                    if val_pat is not None and not bool(getattr(val_pat, "IsReadOnly", False)):
                        val_pat.SetValue(value)
                        return True, "Set text via UIA ValuePattern"
                    return False, "No writable ValuePattern on control"

                if act == "select":
                    sel = target_ctrl.GetPattern(auto.PatternId.SelectionItemPattern)
                    if sel is not None:
                        sel.Select()
                        return True, "Selected via UIA SelectionItemPattern"
                    return False, "No SelectionItemPattern on control"
        except Exception as exc:
            return False, f"UIA pattern failed: {exc}"

        return False, "Unsupported UIA action"

    def _locate_live_control(self, root: Any, target: UIElementInfo) -> Any | None:
        queue: deque[tuple[Any, int]] = deque([(root, 0)])
        visited = 0
        target_name = target.name.replace("[UNTRUSTED_DATA] ", "").strip().lower()

        while queue and visited < 400:
            ctrl, depth = queue.popleft()
            visited += 1
            auto_id = str(getattr(ctrl, "AutomationId", "") or "").strip()
            raw_name = str(getattr(ctrl, "Name", "") or "").strip().lower()
            rect = self._extract_rect(ctrl)
            if depth > 0 and rect is not None:
                same_rect = (
                    abs(rect.left - target.rect.left) <= 4
                    and abs(rect.top - target.rect.top) <= 4
                )
                if target.automation_id and auto_id == target.automation_id and same_rect:
                    return ctrl
                if target_name and raw_name == target_name and same_rect:
                    return ctrl
            if depth < 6:
                try:
                    for child in ctrl.GetChildren():
                        queue.append((child, depth + 1))
                except Exception:
                    continue
        return None


def _strip_untrusted_prefix(text: str) -> str:
    prefix = "[UNTRUSTED_DATA]"
    cleaned = (text or "").strip()
    if cleaned.startswith(prefix):
        return cleaned[len(prefix) :].strip()
    return cleaned


def match_ui_element(
    query: str,
    elements: list[UIElementInfo] | tuple[UIElementInfo, ...],
    *,
    element_type: str | None = None,
) -> tuple[UIElementInfo | None, list[UIElementInfo]]:
    """Find best matching UI element semantically using name, automation_id, type, and fuzzy match."""
    q_norm = _norm_text(query)
    if not q_norm:
        return None, []
    want_type = element_type.strip().lower() if element_type else None

    scored: list[tuple[tuple[int, float, int], UIElementInfo]] = []
    for el in elements:
        if not el.enabled:
            continue
        if want_type and el.control_type != want_type and want_type not in el.raw_control_type.lower():
            continue

        clean_name = _norm_text(_strip_untrusted_prefix(el.name))
        auto_norm = _norm_text(el.automation_id)
        actionable_bonus = 1 if el.control_type in {"button", "input", "checkbox", "menuitem", "listitem", "tab", "link"} else 0

        tier = 0
        ratio = 0.0
        if q_norm == clean_name or (auto_norm and q_norm == auto_norm):
            tier, ratio = 4, 1.0
        elif q_norm in clean_name.split() or (clean_name and clean_name.startswith(q_norm + " ")):
            tier, ratio = 3, 0.95
        elif len(q_norm) >= 3 and (q_norm in clean_name or (auto_norm and q_norm in auto_norm)):
            tier, ratio = 2, 0.85
        elif len(q_norm) >= 4 and clean_name:
            ratio = SequenceMatcher(None, q_norm, clean_name).ratio()
            if ratio >= 0.72:
                tier = 1

        if tier > 0:
            scored.append(((tier, ratio, actionable_bonus), el))

    if not scored:
        return None, []

    scored.sort(key=lambda item: item[0], reverse=True)
    return scored[0][1], [item[1] for item in scored[:5]]


class UIRecognitionEngine:
    """Combines Windows UI Automation (primary) with Gemini Visual fallback."""

    def __init__(
        self,
        *,
        uia_backend: Any | None = None,
        visual_analyzer: VisualAnalyzer | None = None,
    ) -> None:
        self.uia = uia_backend or Win32UIABackend()
        self.visual_analyzer = visual_analyzer

    def inspect_active_window(self, *, hwnd: int | None = None, max_elements: int = 80) -> UITreeSnapshot:
        """Inspect accessible elements in the active/target window."""
        return self.uia.inspect_window(hwnd=hwnd, max_elements=max_elements)

    async def find_element(
        self,
        query: str,
        *,
        element_type: str | None = None,
        hwnd: int | None = None,
        snapshot: UITreeSnapshot | None = None,
        screen: CapturedScreen | None = None,
    ) -> tuple[UIElementInfo | None, list[UIElementInfo], UITreeSnapshot, VisualAnalysisResult | None]:
        """Locate an interface element via UIA first, falling back to Vision if unavailable."""
        snap = snapshot if snapshot is not None else await asyncio.to_thread(self.inspect_active_window, hwnd=hwnd)
        best, candidates = match_ui_element(query, snap.elements, element_type=element_type)
        if best is not None:
            return best, candidates, snap, None

        if screen is not None and self.visual_analyzer is not None:
            vis = await self.visual_analyzer.analyze(
                screen,
                question=f"Locate the UI element '{query}'" + (f" (type: {element_type})" if element_type else ""),
            )
            vis_elements = [
                UIElementInfo(
                    name=ve.name,
                    control_type=ve.element_type,
                    raw_control_type=f"Visual:{ve.element_type}",
                    automation_id="",
                    rect=CaptureRect(max(0, ve.screen_x - 12), max(0, ve.screen_y - 12), 24, 24),
                    enabled=True,
                    is_password=_is_sensitive_field(ve.name, "", False),
                    supported_actions=("click",),
                    source="vision",
                    confidence=ve.confidence,
                )
                for ve in vis.elements
            ]
            v_best, v_cands = match_ui_element(query, vis_elements, element_type=element_type)
            return v_best, v_cands, snap, vis

        return None, [], snap, None


# Need asyncio imported for find_element.
import asyncio
