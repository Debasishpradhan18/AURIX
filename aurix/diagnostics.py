"""Crash diagnostics and secret-redacted runtime error reporting for AURIX 1.0.0."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import sys
import traceback
from typing import Iterable

from aurix.memory.extractor import contains_secret_pattern
from aurix.security import redact_secrets


def write_crash_report(
    workspace_dir: Path,
    exc_type: type[BaseException],
    exc_value: BaseException,
    exc_tb: object,
    *,
    secrets_to_redact: Iterable[str] = (),
) -> Path | None:
    """Write a secret-scrubbed crash report to `workspace/crash_reports/` safely."""
    try:
        crash_dir = Path(workspace_dir) / "crash_reports"
        crash_dir.mkdir(parents=True, exist_ok=True)
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        out_path = crash_dir / f"aurix_crash_{ts}.log"
        raw_tb = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))  # type: ignore[arg-type]
        scrubbed = redact_secrets(raw_tb, secrets_to_redact)
        if contains_secret_pattern(scrubbed):
            scrubbed = "[CRASH TRACE PARTIALLY REDACTED DUE TO SENSITIVE PATTERN]\n" + f"{exc_type.__name__}: {redact_secrets(str(exc_value), secrets_to_redact)}"
        out_path.write_text(
            f"AURIX Crash Report ({datetime.now(timezone.utc).isoformat()})\n"
            f"Python: {sys.version}\n\n{scrubbed}",
            encoding="utf-8",
        )
        return out_path
    except Exception:
        return None


def install_crash_handler(
    workspace_dir: Path,
    *,
    secrets_to_redact: Iterable[str] = (),
) -> Path:
    """Install a secret-safe `sys.excepthook` wrapping the previous hook and return crash directory."""
    crash_dir = Path(workspace_dir) / "crash_reports"
    crash_dir.mkdir(parents=True, exist_ok=True)
    prev_hook = sys.excepthook

    def _hook(exc_type: type[BaseException], exc_value: BaseException, exc_tb: object) -> None:
        write_crash_report(
            workspace_dir,
            exc_type,
            exc_value,
            exc_tb,
            secrets_to_redact=secrets_to_redact,
        )
        if prev_hook is not None:
            prev_hook(exc_type, exc_value, exc_tb)  # type: ignore[arg-type]

    sys.excepthook = _hook
    return crash_dir
