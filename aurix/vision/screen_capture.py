"""M4.1 — Permission-based, DPI-aware, multi-monitor, in-memory screen capture engine."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
import io
import os
from pathlib import Path
from typing import Any, Callable, Literal

try:
    import mss
except ImportError:  # pragma: no cover - optional fallback
    mss = None  # type: ignore[assignment]

try:
    from PIL import Image
except ImportError:  # pragma: no cover - optional fallback
    Image = None  # type: ignore[assignment]

try:
    import psutil
except ImportError:  # pragma: no cover - optional fallback
    psutil = None  # type: ignore[assignment]

from aurix.security import resolve_workspace_path


CaptureMode = Literal["active_window", "monitor", "region", "full_virtual"]
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DPI_CONTEXT_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
_dpi_initialized = False


class ScreenPermissionError(PermissionError):
    """Raised when screen capture is attempted without explicit user permission."""


@dataclass(frozen=True, slots=True)
class CaptureRect:
    """Physical screen rectangle in virtual desktop coordinates."""

    left: int
    top: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height

    def to_mss_dict(self) -> dict[str, int]:
        return {
            "left": int(self.left),
            "top": int(self.top),
            "width": int(self.width),
            "height": int(self.height),
        }

    def clamp_to(self, bounds: "CaptureRect") -> "CaptureRect":
        """Clamp rectangle strictly inside `bounds`, returning at least 1x1 if overlapping."""
        left = max(self.left, bounds.left)
        top = max(self.top, bounds.top)
        right = min(self.right, bounds.right)
        bottom = min(self.bottom, bounds.bottom)
        width = max(1, right - left)
        height = max(1, bottom - top)
        if right <= left or bottom <= top:
            return bounds
        return CaptureRect(left=left, top=top, width=width, height=height)


@dataclass(frozen=True, slots=True)
class MonitorInfo:
    """Metadata for a connected display monitor."""

    index: int
    left: int
    top: int
    width: int
    height: int
    is_primary: bool = False

    @property
    def rect(self) -> CaptureRect:
        return CaptureRect(self.left, self.top, self.width, self.height)


@dataclass(frozen=True, slots=True)
class CapturedScreen:
    """In-memory optimized screenshot with scaling metadata for accurate coordinate mapping."""

    image_bytes: bytes
    mime_type: str
    width: int
    height: int
    original_width: int
    original_height: int
    scale_x: float
    scale_y: float
    capture_rect: CaptureRect
    mode: str
    window_title: str = ""
    process_name: str = ""
    saved_path: Path | None = None

    def to_screen_coords(self, image_x: int | float, image_y: int | float) -> tuple[int, int]:
        """Map coordinates from the resized AI image back to physical virtual-desktop coordinates."""
        clamped_x = max(0.0, min(float(self.width), float(image_x)))
        clamped_y = max(0.0, min(float(self.height), float(image_y)))
        phys_x = self.capture_rect.left + int(round(clamped_x * self.scale_x))
        phys_y = self.capture_rect.top + int(round(clamped_y * self.scale_y))
        return phys_x, phys_y


def ensure_dpi_awareness() -> bool:
    """Enable Per-Monitor V2 DPI awareness on Windows so coordinates match physical pixels."""
    global _dpi_initialized
    if _dpi_initialized or os.name != "nt":
        return _dpi_initialized

    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return False

    try:
        windll.user32.SetProcessDpiAwarenessContext(_DPI_CONTEXT_PER_MONITOR_AWARE_V2)
        _dpi_initialized = True
        return True
    except Exception:
        pass

    try:
        windll.shcore.SetProcessDpiAwareness(2)
        _dpi_initialized = True
        return True
    except Exception:
        pass

    try:
        windll.user32.SetProcessDPIAware()
        _dpi_initialized = True
        return True
    except Exception:
        return False


def get_active_window_info() -> tuple[CaptureRect | None, str, str]:
    """Return (CaptureRect, window_title, process_name) for the current Windows foreground window."""
    if os.name != "nt":
        return None, "", ""
    ensure_dpi_awareness()
    windll = getattr(ctypes, "windll", None)
    if windll is None:
        return None, "", ""

    user32 = windll.user32
    hwnd = int(user32.GetForegroundWindow())
    if not hwnd:
        return None, "", ""

    length = int(user32.GetWindowTextLengthW(hwnd))
    title = ""
    if length > 0:
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()

    pid_val = wintypes.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
    proc_name = ""
    if psutil is not None and pid_val.value > 0:
        try:
            proc_name = psutil.Process(int(pid_val.value)).name()
        except Exception:
            proc_name = ""

    rect = wintypes.RECT()
    dwm_ok = False
    dwmapi = getattr(windll, "dwmapi", None)
    if dwmapi is not None:
        try:
            hr = dwmapi.DwmGetWindowAttribute(
                hwnd,
                _DWMWA_EXTENDED_FRAME_BOUNDS,
                ctypes.byref(rect),
                ctypes.sizeof(rect),
            )
            dwm_ok = hr == 0
        except Exception:
            dwm_ok = False

    if not dwm_ok:
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None, title, proc_name

    width = int(rect.right - rect.left)
    height = int(rect.bottom - rect.top)
    if width <= 0 or height <= 0:
        return None, title, proc_name

    return CaptureRect(int(rect.left), int(rect.top), width, height), title, proc_name


class ScreenCaptureEngine:
    """Permission-gated, on-demand screen capture supporting multi-monitor and scaling."""

    def __init__(
        self,
        workspace_dir: Path,
        *,
        mss_factory: Callable[[], Any] | None = None,
        active_window_fn: Callable[[], tuple[CaptureRect | None, str, str]] | None = None,
        on_capture_notice: Callable[[str], None] | None = None,
        max_dimension: int = 1600,
    ) -> None:
        self.workspace_dir = Path(workspace_dir)
        default_mss = (getattr(mss, "MSS", None) or getattr(mss, "mss", None)) if mss is not None else None
        self._mss_factory = mss_factory or default_mss
        self._active_window_fn = active_window_fn or get_active_window_info
        self._on_capture_notice = on_capture_notice
        self.max_dimension = max(320, int(max_dimension))
        self.session_permission_granted = False

    def set_session_permission(self, granted: bool) -> None:
        """Set whether the user has explicitly granted screen capture for the current session."""
        self.session_permission_granted = bool(granted)

    def has_permission(self, confirmed: bool) -> bool:
        return bool(confirmed or self.session_permission_granted)

    def list_monitors(self) -> list[MonitorInfo]:
        """Return physical monitor descriptors (1-based indices) without capturing pixels."""
        if self._mss_factory is None:
            raise RuntimeError("mss is not installed.")
        ensure_dpi_awareness()
        with self._mss_factory() as sct:
            monitors = list(sct.monitors)
            result: list[MonitorInfo] = []
            for idx in range(1, len(monitors)):
                m = monitors[idx]
                result.append(
                    MonitorInfo(
                        index=idx,
                        left=int(m["left"]),
                        top=int(m["top"]),
                        width=int(m["width"]),
                        height=int(m["height"]),
                        is_primary=(idx == 1),
                    )
                )
            return result

    def capture(
        self,
        mode: CaptureMode = "active_window",
        *,
        monitor_index: int = 1,
        region: CaptureRect | None = None,
        confirmed: bool = False,
        save_to_disk: bool = False,
        label: str = "screen",
        max_dimension: int | None = None,
        prefer_jpeg: bool = True,
    ) -> CapturedScreen:
        """Capture screen on demand in memory; save only when explicitly requested."""
        if not self.has_permission(confirmed):
            raise ScreenPermissionError(
                "Permission required before capturing or reading screen content."
            )
        if self._mss_factory is None:
            raise RuntimeError("mss is not installed.")
        if Image is None:
            raise RuntimeError("Pillow is not installed.")

        ensure_dpi_awareness()
        if self._on_capture_notice is not None:
            try:
                self._on_capture_notice(f"Screen access active (mode={mode}, in-memory={not save_to_disk}).")
            except Exception:
                pass

        with self._mss_factory() as sct:
            monitors = list(sct.monitors)
            if not monitors:
                raise RuntimeError("No display monitors detected.")
            virtual = CaptureRect(
                left=int(monitors[0]["left"]),
                top=int(monitors[0]["top"]),
                width=int(monitors[0]["width"]),
                height=int(monitors[0]["height"]),
            )

            window_title = ""
            process_name = ""
            if mode == "active_window":
                win_rect, window_title, process_name = self._active_window_fn()
                if win_rect is not None:
                    target_rect = win_rect.clamp_to(virtual)
                else:
                    fallback = monitors[1] if len(monitors) > 1 else monitors[0]
                    target_rect = CaptureRect(
                        int(fallback["left"]),
                        int(fallback["top"]),
                        int(fallback["width"]),
                        int(fallback["height"]),
                    )
            elif mode == "monitor":
                if monitor_index < 1 or monitor_index >= len(monitors):
                    raise ValueError(
                        f"Monitor {monitor_index} unavailable (available: 1..{max(1, len(monitors) - 1)})."
                    )
                m = monitors[monitor_index]
                target_rect = CaptureRect(int(m["left"]), int(m["top"]), int(m["width"]), int(m["height"]))
            elif mode == "region":
                if region is None or region.width <= 0 or region.height <= 0:
                    raise ValueError("Capture mode 'region' requires positive width and height.")
                target_rect = region.clamp_to(virtual)
            elif mode == "full_virtual":
                target_rect = virtual
            else:
                raise ValueError(f"Unsupported capture mode '{mode}'.")

            raw_shot = sct.grab(target_rect.to_mss_dict())
            img = Image.frombytes("RGB", raw_shot.size, raw_shot.bgra, "raw", "BGRX")

        orig_w, orig_h = img.size
        cap_dim = max(320, int(max_dimension or self.max_dimension))
        if max(orig_w, orig_h) > cap_dim:
            ratio = cap_dim / float(max(orig_w, orig_h))
            new_w = max(1, int(round(orig_w * ratio)))
            new_h = max(1, int(round(orig_h * ratio)))
            resampling = getattr(Image, "Resampling", Image).LANCZOS
            img = img.resize((new_w, new_h), resampling)

        out_w, out_h = img.size
        scale_x = orig_w / float(out_w)
        scale_y = orig_h / float(out_h)

        buf = io.BytesIO()
        if prefer_jpeg:
            img.save(buf, format="JPEG", quality=85, optimize=True)
            mime_type = "image/jpeg"
        else:
            img.save(buf, format="PNG", optimize=True)
            mime_type = "image/png"
        image_bytes = buf.getvalue()

        saved_path: Path | None = None
        if save_to_disk:
            screenshots_dir = self.workspace_dir / "screenshots"
            safe_stem = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in (label or "screen"))[:40]
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            target_file = resolve_workspace_path(screenshots_dir, f"{safe_stem}_{stamp}.png")
            img.save(target_file, format="PNG")
            saved_path = target_file

        return CapturedScreen(
            image_bytes=image_bytes,
            mime_type=mime_type,
            width=out_w,
            height=out_h,
            original_width=orig_w,
            original_height=orig_h,
            scale_x=scale_x,
            scale_y=scale_y,
            capture_rect=target_rect,
            mode=mode,
            window_title=window_title,
            process_name=process_name,
            saved_path=saved_path,
        )
