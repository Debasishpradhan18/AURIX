"""M9.6 System Health Monitoring checking CPU, RAM, disk, audio, DB & Live session health."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Callable

try:
    import psutil
except ImportError:  # pragma: no cover
    psutil = None  # type: ignore[assignment]

from aurix.recovery.models import HealthSnapshot


class SystemHealthMonitor:
    """Non-blocking runtime health probe with injectable overrides for deterministic testing."""

    def __init__(
        self,
        *,
        workspace_dir: Path,
        cpu_warn_pct: float = 90.0,
        ram_warn_pct: float = 92.0,
        disk_min_gb: float = 1.0,
        metrics_provider: Callable[[], tuple[float, float, float, float]] | None = None,
        audio_probe: Callable[[], bool] | None = None,
        db_probe: Callable[[], bool] | None = None,
        live_probe: Callable[[], bool] | None = None,
    ) -> None:
        self.workspace_dir = Path(workspace_dir)
        self.cpu_warn_pct = float(cpu_warn_pct)
        self.ram_warn_pct = float(ram_warn_pct)
        self.disk_min_gb = float(disk_min_gb)
        self._metrics_provider = metrics_provider
        self._audio_probe = audio_probe
        self._db_probe = db_probe
        self._live_probe = live_probe

    def check(self) -> HealthSnapshot:
        """Collect current system and AURIX subsystem health without raising."""
        cpu = 0.0
        ram = 0.0
        disk_gb = 100.0
        rss_mb = 0.0
        warnings: list[str] = []

        if self._metrics_provider is not None:
            try:
                cpu, ram, disk_gb, rss_mb = self._metrics_provider()
            except Exception as exc:
                warnings.append(f"Health probe error: {exc}")
        elif psutil is not None:
            try:
                cpu = float(psutil.cpu_percent(interval=None))
                ram = float(psutil.virtual_memory().percent)
                anchor = os.path.abspath(os.fspath(self.workspace_dir))
                if not os.path.exists(anchor):
                    anchor = os.path.dirname(anchor) or "."
                disk_gb = round(psutil.disk_usage(anchor).free / (1024 ** 3), 2)
                rss_mb = round(psutil.Process().memory_info().rss / (1024 ** 2), 1)
            except Exception as exc:
                warnings.append(f"psutil telemetry error: {exc}")

        audio_ok = True
        if self._audio_probe is not None:
            try:
                audio_ok = bool(self._audio_probe())
            except Exception:
                audio_ok = False

        db_ok = True
        if self._db_probe is not None:
            try:
                db_ok = bool(self._db_probe())
            except Exception:
                db_ok = False

        live_ok = True
        if self._live_probe is not None:
            try:
                live_ok = bool(self._live_probe())
            except Exception:
                live_ok = False

        critical = False
        degraded = False

        if disk_gb < self.disk_min_gb:
            warnings.append(f"Low disk space ({disk_gb:.2f} GB free < {self.disk_min_gb:.1f} GB).")
            critical = True
        if ram >= self.ram_warn_pct:
            warnings.append(f"High memory pressure (RAM {ram:.1f}%).")
            degraded = True
        if cpu >= self.cpu_warn_pct:
            warnings.append(f"High CPU load ({cpu:.1f}%).")
            degraded = True
        if not db_ok:
            warnings.append("Local SQLite memory/workflow store failed health probe.")
            critical = True
        if not audio_ok:
            warnings.append("Audio subsystem reported unavailable.")
            degraded = True
        if not live_ok:
            warnings.append("Gemini Live session is currently disconnected/offline.")
            degraded = True

        status = "critical" if critical else ("degraded" if degraded else "healthy")
        return HealthSnapshot(
            status=status,  # type: ignore[arg-type]
            cpu_percent=cpu,
            ram_percent=ram,
            disk_free_gb=disk_gb,
            app_rss_mb=rss_mb,
            audio_ok=audio_ok,
            db_ok=db_ok,
            live_connected=live_ok,
            warnings=warnings,
        )
