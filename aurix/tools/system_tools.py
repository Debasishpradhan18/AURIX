"""Windows system volume, authorized folder/file search, screenshot, and resource tools."""

from __future__ import annotations

from collections import deque
from datetime import datetime
import os
from pathlib import Path
import shutil
import subprocess
from typing import Any, Callable, Iterable

try:
    import comtypes
except ImportError:  # pragma: no cover - optional fallback
    comtypes = None  # type: ignore[assignment]

try:
    from PIL import ImageGrab
except ImportError:  # pragma: no cover - optional fallback
    ImageGrab = None  # type: ignore[assignment]

try:
    import psutil
except ImportError:  # pragma: no cover - optional fallback
    psutil = None  # type: ignore[assignment]

try:
    from pycaw.pycaw import AudioUtilities
except ImportError:  # pragma: no cover - optional fallback
    AudioUtilities = None  # type: ignore[assignment]

from aurix.actions import ActionResult
from aurix.security import (
    PolicyError,
    _is_reparse_or_symlink,
    resolve_authorized_folder,
    resolve_workspace_path,
    sanitize_untrusted_text,
)


class PycawVolumeBackend:
    """Windows Core Audio endpoint volume controller using pycaw."""

    def _with_endpoint(self, fn: Callable[[Any], Any]) -> Any:
        if AudioUtilities is None:
            raise RuntimeError("pycaw is not installed.")
        initialized = False
        if comtypes is not None:
            try:
                comtypes.CoInitialize()
                initialized = True
            except Exception:
                initialized = False
        try:
            speaker = AudioUtilities.GetSpeakers()
            endpoint = getattr(speaker, "EndpointVolume", None)
            if endpoint is None:
                raise RuntimeError("No active Windows speaker EndpointVolume found.")
            return fn(endpoint)
        finally:
            if initialized and comtypes is not None:
                try:
                    comtypes.CoUninitialize()
                except Exception:
                    pass

    def get_volume(self) -> tuple[int, bool]:
        def _op(ep: Any) -> tuple[int, bool]:
            scalar = float(ep.GetMasterVolumeLevelScalar())
            muted = bool(ep.GetMute())
            return int(round(scalar * 100.0)), muted

        return self._with_endpoint(_op)

    def set_volume(self, percent: int) -> tuple[int, bool]:
        clamped = max(0, min(100, int(percent)))

        def _op(ep: Any) -> tuple[int, bool]:
            ep.SetMasterVolumeLevelScalar(clamped / 100.0, None)
            scalar = float(ep.GetMasterVolumeLevelScalar())
            muted = bool(ep.GetMute())
            return int(round(scalar * 100.0)), muted

        return self._with_endpoint(_op)

    def set_mute(self, muted: bool) -> tuple[int, bool]:
        def _op(ep: Any) -> tuple[int, bool]:
            ep.SetMute(1 if muted else 0, None)
            scalar = float(ep.GetMasterVolumeLevelScalar())
            is_muted = bool(ep.GetMute())
            return int(round(scalar * 100.0)), is_muted

        return self._with_endpoint(_op)


def _default_folder_launcher(folder_path: Path) -> int | None:
    creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    proc = subprocess.Popen(
        ["explorer.exe", str(folder_path)],
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )
    return proc.pid


def _default_screenshot_grab() -> Any:
    if ImageGrab is None:
        raise RuntimeError("Pillow ImageGrab is unavailable.")
    return ImageGrab.grab()


class SystemController:
    """Provides verified system volume, folder navigation, file search, screenshots, and telemetry."""

    def __init__(
        self,
        workspace_dir: Path,
        *,
        allowed_dirs: Iterable[Path] = (),
        volume_backend: Any | None = None,
        folder_launcher: Callable[[Path], int | None] | None = None,
        window_verifier: Callable[[str, int | None], bool] | None = None,
        screenshot_fn: Callable[[], Any] | None = None,
        stats_backend: Any | None = None,
    ) -> None:
        self.workspace_dir = Path(workspace_dir)
        self.allowed_dirs = tuple(allowed_dirs)
        self._volume = volume_backend or PycawVolumeBackend()
        self._folder_launcher = folder_launcher or _default_folder_launcher
        self._window_verifier = window_verifier
        self._screenshot_fn = screenshot_fn or _default_screenshot_grab
        self._psutil = stats_backend if stats_backend is not None else psutil

    def validate_volume_args(self, args: dict[str, Any]) -> dict[str, Any]:
        action = str(args["action"]).lower()
        if action == "set":
            if "level" not in args:
                raise PolicyError("INVALID_ARGUMENT", "control_volume action 'set' requires 'level' (0-100).")
            level = int(args["level"])
            if not 0 <= level <= 100:
                raise PolicyError("INVALID_ARGUMENT", "Volume level must be between 0 and 100.")
        if "step" in args:
            step = int(args["step"])
            if not 1 <= step <= 50:
                raise PolicyError("INVALID_ARGUMENT", "Volume step must be between 1 and 50.")
        return {**args, "action": action}

    def control_volume(
        self,
        action: str,
        level: int | None = None,
        step: int = 10,
        *,
        action_id: str,
    ) -> ActionResult:
        """Read or adjust Windows master speaker volume and verify resulting level."""
        act = action.strip().lower()
        try:
            if act == "get":
                vol, muted = self._volume.get_volume()
            elif act == "set":
                assert level is not None
                vol, muted = self._volume.set_volume(max(0, min(100, int(level))))
            elif act == "up":
                cur, _ = self._volume.get_volume()
                vol, muted = self._volume.set_volume(min(100, cur + int(step)))
            elif act == "down":
                cur, _ = self._volume.get_volume()
                vol, muted = self._volume.set_volume(max(0, cur - int(step)))
            elif act == "mute":
                vol, muted = self._volume.set_mute(True)
            elif act == "unmute":
                vol, muted = self._volume.set_mute(False)
            else:
                return ActionResult(
                    action_id=action_id,
                    tool_name="control_volume",
                    status="failed",
                    ok=False,
                    message=f"Unsupported volume action '{action}'.",
                    error_code="INVALID_ARGUMENT",
                )
        except Exception as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="control_volume",
                status="failed",
                ok=False,
                message=f"Failed to control system volume: {exc}",
                error_code="VOLUME_ERROR",
            )

        mute_text = " (muted)" if muted else ""
        return ActionResult(
            action_id=action_id,
            tool_name="control_volume",
            status="verified",
            ok=True,
            message=f"System volume is {vol}%{mute_text}.",
            evidence={"volume_percent": vol, "muted": muted, "action": act},
        )

    def open_folder(self, folder: str, *, action_id: str) -> ActionResult:
        """Open an authorized Windows folder in File Explorer safely."""
        try:
            resolved = resolve_authorized_folder(folder, self.workspace_dir, self.allowed_dirs)
        except PolicyError as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="open_folder",
                status="failed",
                ok=False,
                message=exc.message,
                error_code=exc.error_code,
            )

        try:
            pid = self._folder_launcher(resolved)
        except OSError as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="open_folder",
                status="failed",
                ok=False,
                message=f"Failed to open folder '{resolved}': {exc}",
                error_code="LAUNCH_FAILED",
            )

        verified = False
        if self._window_verifier is not None:
            try:
                verified = bool(self._window_verifier(resolved.name, pid))
            except Exception:
                verified = False

        if verified:
            return ActionResult(
                action_id=action_id,
                tool_name="open_folder",
                status="verified",
                ok=True,
                message=f"Opened folder '{resolved.name}' at {resolved} and verified File Explorer window.",
                evidence={"path": str(resolved), "pid": pid, "window_verified": True},
                artifact_paths=[str(resolved)],
            )

        return ActionResult(
            action_id=action_id,
            tool_name="open_folder",
            status="unverified",
            ok=True,
            message=(
                f"Launched File Explorer for '{resolved.name}' ({resolved}); "
                "window visibility not independently verified."
            ),
            evidence={"path": str(resolved), "pid": pid, "window_verified": False},
            artifact_paths=[str(resolved)],
        )

    def search_files(
        self,
        query: str,
        folder: str = "downloads",
        max_results: int = 20,
        *,
        action_id: str,
    ) -> ActionResult:
        """Search bounded files inside an authorized directory without following symlinks."""
        try:
            root = resolve_authorized_folder(folder, self.workspace_dir, self.allowed_dirs)
        except PolicyError as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="search_files",
                status="failed",
                ok=False,
                message=exc.message,
                error_code=exc.error_code,
            )

        needle = query.strip().lower()
        query_tokens = [tok for tok in needle.replace("_", " ").replace("-", " ").split() if tok]
        limit = max(1, min(50, int(max_results)))
        max_depth = 4
        max_scanned = 5000
        scanned = 0
        matches: list[dict[str, Any]] = []

        queue: deque[tuple[Path, int]] = deque([(root, 0)])
        while queue and len(matches) < limit and scanned < max_scanned:
            cur_dir, depth = queue.popleft()
            try:
                with os.scandir(cur_dir) as it:
                    for entry in it:
                        scanned += 1
                        if scanned > max_scanned:
                            break
                        entry_path = Path(entry.path)
                        if _is_reparse_or_symlink(entry_path):
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            if depth < max_depth:
                                queue.append((entry_path, depth + 1))
                        elif entry.is_file(follow_symlinks=False):
                            fname_l = entry.name.lower()
                            fname_norm = fname_l.replace("_", " ").replace("-", " ")
                            matched = (needle in fname_l) or (
                                bool(query_tokens) and all(tok in fname_norm for tok in query_tokens)
                            )
                            if matched:
                                stat_res = entry.stat(follow_symlinks=False)
                                matches.append(
                                    {
                                        "name": sanitize_untrusted_text(entry.name, max_chars=160),
                                        "path": str(entry_path),
                                        "size_bytes": stat_res.st_size,
                                    }
                                )
                                if len(matches) >= limit:
                                    break
            except OSError:
                continue

        return ActionResult(
            action_id=action_id,
            tool_name="search_files",
            status="verified",
            ok=True,
            message=f"Found {len(matches)} matching files in '{root.name}' (scanned {scanned} entries).",
            evidence={"folder": str(root), "scanned": scanned, "matches": matches},
            artifact_paths=[m["path"] for m in matches],
        )

    def capture_screenshot(
        self,
        confirmed: bool = False,
        label: str = "screen",
        *,
        action_id: str,
    ) -> ActionResult:
        """Capture a screenshot into workspace/screenshots/ only after explicit user permission."""
        if not confirmed:
            return ActionResult(
                action_id=action_id,
                tool_name="capture_screenshot",
                status="approval_required",
                ok=False,
                message=(
                    "Permission required before capturing a screenshot of your display. "
                    "Ask the user to confirm, then retry with confirmed=true."
                ),
                error_code="CONFIRMATION_REQUIRED",
            )

        screenshots_dir = self.workspace_dir / "screenshots"
        safe_stem = "".join(ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in (label or "screen"))[:40]
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"{safe_stem}_{timestamp}.png"

        try:
            target = resolve_workspace_path(screenshots_dir, filename)
            img = self._screenshot_fn()
            img.save(target, format="PNG")
            size_bytes = target.stat().st_size
            dims = getattr(img, "size", None)
        except PolicyError as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="capture_screenshot",
                status="failed",
                ok=False,
                message=exc.message,
                error_code=exc.error_code,
            )
        except Exception as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="capture_screenshot",
                status="failed",
                ok=False,
                message=f"Failed to capture screenshot: {exc}",
                error_code="SCREENSHOT_FAILED",
            )

        return ActionResult(
            action_id=action_id,
            tool_name="capture_screenshot",
            status="verified",
            ok=True,
            message=f"Captured screenshot '{filename}' ({size_bytes} bytes).",
            evidence={"filename": filename, "size_bytes": size_bytes, "dimensions": dims},
            artifact_paths=[str(target)],
        )

    def get_system_info(self, *, action_id: str) -> ActionResult:
        """Retrieve verified CPU, memory, disk, and battery status."""
        if self._psutil is None:
            return ActionResult(
                action_id=action_id,
                tool_name="get_system_info",
                status="failed",
                ok=False,
                message="psutil is unavailable to read system resources.",
                error_code="PSUTIL_UNAVAILABLE",
            )

        try:
            cpu_pct = float(self._psutil.cpu_percent(interval=0.1))
            mem = self._psutil.virtual_memory()
            disk_anchor = os.path.abspath(os.fspath(self.workspace_dir))
            disk = self._psutil.disk_usage(disk_anchor)
            battery = self._psutil.sensors_battery()
        except Exception as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="get_system_info",
                status="failed",
                ok=False,
                message=f"Failed to read system resources: {exc}",
                error_code="SYSTEM_INFO_ERROR",
            )

        ram_used_gb = round((mem.total - mem.available) / (1024 ** 3), 2)
        ram_total_gb = round(mem.total / (1024 ** 3), 2)
        disk_free_gb = round(disk.free / (1024 ** 3), 2)
        disk_total_gb = round(disk.total / (1024 ** 3), 2)
        bat_info = (
            {"percent": int(round(battery.percent)), "plugged_in": bool(battery.power_plugged)}
            if battery is not None
            else None
        )

        msg = (
            f"CPU usage is {cpu_pct:.1f}%, RAM {ram_used_gb}/{ram_total_gb} GB ({mem.percent}%), "
            f"Disk free {disk_free_gb}/{disk_total_gb} GB."
        )
        if bat_info is not None:
            plug_str = "plugged in" if bat_info["plugged_in"] else "on battery"
            msg += f" Battery {bat_info['percent']}% ({plug_str})."

        return ActionResult(
            action_id=action_id,
            tool_name="get_system_info",
            status="verified",
            ok=True,
            message=msg,
            evidence={
                "cpu_percent": cpu_pct,
                "ram_used_gb": ram_used_gb,
                "ram_total_gb": ram_total_gb,
                "ram_percent": float(mem.percent),
                "disk_free_gb": disk_free_gb,
                "disk_total_gb": disk_total_gb,
                "battery": bat_info,
            },
        )

    _TYPE_BUCKETS: dict[str, str] = {
        ".txt": "Documents",
        ".md": "Documents",
        ".pdf": "Documents",
        ".doc": "Documents",
        ".docx": "Documents",
        ".csv": "Spreadsheets",
        ".xls": "Spreadsheets",
        ".xlsx": "Spreadsheets",
        ".ppt": "Presentations",
        ".pptx": "Presentations",
        ".png": "Images",
        ".jpg": "Images",
        ".jpeg": "Images",
        ".webp": "Images",
        ".gif": "Images",
        ".zip": "Archives",
        ".7z": "Archives",
        ".rar": "Archives",
        ".mp3": "Media",
        ".wav": "Media",
        ".mp4": "Media",
    }

    def organize_folder(
        self,
        folder: str = "downloads",
        mode: str = "by_type",
        preview_only: bool = False,
        confirmed: bool = False,
        *,
        action_id: str,
    ) -> ActionResult:
        """Safely preview or organize top-level files inside an authorized directory without overwriting."""
        org_mode = (mode or "by_type").strip().lower()
        if org_mode not in {"by_type", "by_date"}:
            return ActionResult(
                action_id=action_id,
                tool_name="organize_folder",
                status="failed",
                ok=False,
                message=f"Unsupported organize mode '{mode}'. Use 'by_type' or 'by_date'.",
                error_code="INVALID_ARGUMENT",
            )

        try:
            root = resolve_authorized_folder(folder, self.workspace_dir, self.allowed_dirs)
        except PolicyError as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="organize_folder",
                status="failed",
                ok=False,
                message=exc.message,
                error_code=exc.error_code,
            )

        if not root.exists() or not root.is_dir():
            return ActionResult(
                action_id=action_id,
                tool_name="organize_folder",
                status="failed",
                ok=False,
                message=f"Target folder '{root}' does not exist.",
                error_code="FOLDER_NOT_FOUND",
            )

        planned_moves: list[dict[str, str]] = []
        try:
            with os.scandir(root) as it:
                for entry in it:
                    entry_path = Path(entry.path)
                    if _is_reparse_or_symlink(entry_path) or not entry.is_file(follow_symlinks=False):
                        continue
                    if entry.name.endswith(".db") or entry.name.endswith(".db-wal") or entry.name.endswith(".db-shm"):
                        continue
                    if org_mode == "by_type":
                        bucket = self._TYPE_BUCKETS.get(entry_path.suffix.lower(), "Other")
                    else:
                        mtime = entry.stat(follow_symlinks=False).st_mtime
                        bucket = datetime.fromtimestamp(mtime).strftime("%Y-%m")

                    dest_dir = root / bucket
                    dest = dest_dir / entry.name
                    suffix_idx = 1
                    while dest.exists():
                        dest = dest_dir / f"{entry_path.stem}_{suffix_idx}{entry_path.suffix}"
                        suffix_idx += 1
                    planned_moves.append(
                        {
                            "filename": entry.name,
                            "source": str(entry_path),
                            "destination": str(dest),
                            "bucket": bucket,
                        }
                    )
        except OSError as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="organize_folder",
                status="failed",
                ok=False,
                message=f"Failed scanning '{root.name}': {exc}",
                error_code="ORGANIZE_SCAN_FAILED",
            )

        if not planned_moves:
            return ActionResult(
                action_id=action_id,
                tool_name="organize_folder",
                status="verified",
                ok=True,
                message=f"Folder '{root.name}' has no loose files to organize.",
                evidence={"folder": str(root), "mode": org_mode, "planned_count": 0, "moves": []},
            )

        if preview_only or not confirmed:
            preview_lines = [f"- {m['filename']} -> {m['bucket']}/" for m in planned_moves[:8]]
            return ActionResult(
                action_id=action_id,
                tool_name="organize_folder",
                status="approval_required" if not preview_only else "verified",
                ok=bool(preview_only),
                message=(
                    f"Planned organizing {len(planned_moves)} file(s) in '{root.name}' ({org_mode}):\n"
                    + "\n".join(preview_lines)
                    + ("" if preview_only else "\nConfirm to apply these file moves.")
                ),
                evidence={
                    "folder": str(root),
                    "mode": org_mode,
                    "planned_count": len(planned_moves),
                    "planned_moves": planned_moves,
                },
                error_code=None if preview_only else "CONFIRMATION_REQUIRED",
            )

        moved: list[dict[str, str]] = []
        moved_paths: list[str] = []
        for item in planned_moves:
            src = Path(item["source"])
            dst = Path(item["destination"])
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(src), str(dst))
            if not dst.is_file():
                return ActionResult(
                    action_id=action_id,
                    tool_name="organize_folder",
                    status="failed",
                    ok=False,
                    message=f"Move verification failed: '{dst}' not found after moving '{src.name}'.",
                    error_code="MOVE_VERIFICATION_FAILED",
                )
            moved.append(item)
            moved_paths.append(str(dst))

        return ActionResult(
            action_id=action_id,
            tool_name="organize_folder",
            status="verified",
            ok=True,
            message=f"Organized and verified {len(moved)} file(s) inside '{root.name}' ({org_mode}).",
            evidence={
                "folder": str(root),
                "mode": org_mode,
                "moved_count": len(moved),
                "moves": moved,
            },
            artifact_paths=moved_paths,
        )
