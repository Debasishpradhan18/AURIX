"""General-purpose Windows application discovery (Store/AppUserModelID, Start Menu, Registry, Custom Dirs), fuzzy matching, cache, launch verification, and window management."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field
from difflib import SequenceMatcher
import json
import os
from pathlib import Path
import re
import subprocess
import threading
import time
from typing import Any, Callable, Iterable

try:
    import comtypes
    import comtypes.client
except ImportError:  # pragma: no cover - optional fallback
    comtypes = None  # type: ignore[assignment]

try:
    import psutil
except ImportError:  # pragma: no cover - optional fallback
    psutil = None  # type: ignore[assignment]

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows fallback
    winreg = None  # type: ignore[assignment]

from aurix.actions import ActionResult
from aurix.security import (
    APP_ALLOWLIST,
    PolicyError,
    _is_reparse_or_symlink,
    is_blocked_executable,
)


_BUILTIN_APPS: dict[str, tuple[str, list[str]]] = {
    **APP_ALLOWLIST,
    "paint": ("Paint", ["mspaint.exe"]),
    "mspaint": ("Paint", ["mspaint.exe"]),
    "snipping tool": ("Snipping Tool", ["snippingtool.exe"]),
    "snippingtool": ("Snipping Tool", ["snippingtool.exe"]),
}

_KNOWN_BROWSER_PATHS: dict[str, tuple[str, list[str]]] = {
    "chrome": (
        "Google Chrome",
        [
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        ],
    ),
    "edge": (
        "Microsoft Edge",
        [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        ],
    ),
    "brave": (
        "Brave Browser",
        [
            r"C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
            os.path.expandvars(r"%LOCALAPPDATA%\BraveSoftware\Brave-Browser\Application\brave.exe"),
        ],
    ),
}

_APP_ALIASES: dict[str, tuple[str, ...]] = {
    "calc": ("calculator",),
    "files": ("file explorer", "explorer"),
    "file explorer": ("explorer",),
    "vs code": ("visual studio code", "code"),
    "vscode": ("visual studio code", "code"),
    "word": ("microsoft word", "winword"),
    "excel": ("microsoft excel", "excel"),
    "powerpoint": ("microsoft powerpoint", "powerpnt"),
    "ms edge": ("microsoft edge", "edge"),
    "chrome": ("google chrome",),
    "edge": ("microsoft edge",),
    "brave": ("brave browser",),
    "wa": ("whatsapp",),
    "whatsapp desktop": ("whatsapp",),
    "telegram": ("telegram desktop", "telegram"),
    "zoom": ("zoom workplace", "zoom"),
}

OFFICIAL_WEB_APPS: dict[str, str] = {
    "whatsapp": "https://web.whatsapp.com",
    "spotify": "https://open.spotify.com",
    "telegram": "https://web.telegram.org",
    "discord": "https://discord.com/app",
    "slack": "https://app.slack.com",
    "zoom": "https://app.zoom.us",
    "teams": "https://teams.microsoft.com",
    "microsoft teams": "https://teams.microsoft.com",
    "notion": "https://www.notion.so",
    "figma": "https://www.figma.com",
    "canva": "https://www.canva.com",
    "chatgpt": "https://chatgpt.com",
    "claude": "https://claude.ai",
    "youtube": "https://www.youtube.com",
    "gmail": "https://mail.google.com",
    "google drive": "https://drive.google.com",
    "outlook": "https://outlook.live.com",
}

_SOURCE_PRIORITY: dict[str, int] = {
    "builtin": 6,
    "start_apps": 5,
    "browser_path": 5,
    "registry_app_paths": 4,
    "registry": 4,
    "start_menu": 3,
    "registry_uninstall": 2,
    "custom_dir": 1,
}

_SAFE_APP_ID_RE = re.compile(r"^[A-Za-z0-9._!{}\-\\(): /@]+$")
_NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
_DISALLOWED_LAUNCH_EXTENSIONS = (
    ".bat",
    ".cmd",
    ".ps1",
    ".vbs",
    ".vbe",
    ".js",
    ".jse",
    ".wsf",
    ".msc",
    ".txt",
    ".chm",
    ".hlp",
    ".pdf",
    ".htm",
    ".html",
    ".url",
)
_UNINSTALL_HELPER_TERMS = ("uninstall", "unins0", "setup", "updater", "crashpad", "helper", "repair")


@dataclass(frozen=True, slots=True)
class DiscoveredApp:
    """Installed Windows application metadata."""

    key: str
    display_name: str
    command: tuple[str, ...]
    source: str
    app_id: str | None = None
    target_exe: str | None = None


@dataclass(frozen=True, slots=True)
class DiscoverySnapshot:
    """Cached result of multi-source application discovery."""

    apps: tuple[DiscoveredApp, ...]
    errors: tuple[str, ...] = ()
    refreshed_at: float = 0.0


@dataclass(frozen=True, slots=True)
class WindowInfo:
    """Visible desktop window metadata."""

    hwnd: int
    pid: int
    title: str
    process_name: str
    is_minimized: bool
    is_maximized: bool


def normalize_app_name(name: str) -> str:
    """Normalize an application name for case-insensitive and punctuation-tolerant matching."""
    raw = (name or "").strip().lower()
    if raw.endswith(".exe"):
        raw = raw[:-4]
    return " ".join(_NON_ALNUM_RE.sub(" ", raw).split())


def _is_disallowed_target(name: str, target: str) -> bool:
    name_l = name.strip().lower()
    target_l = target.strip().lower()
    if not name_l or not target_l:
        return True
    if target_l.startswith(("http://", "https://", "mailto:", "ms-settings:")):
        return True
    if name_l.startswith("uninstall ") or any(term in Path(target_l).name for term in ("unins0", "uninstall")):
        return True
    if any(target_l.endswith(ext) for ext in _DISALLOWED_LAUNCH_EXTENSIONS):
        return True
    if is_blocked_executable(target) or is_blocked_executable(name):
        return True
    return False


def _clean_registry_exe(raw_value: str) -> str | None:
    cleaned = raw_value.strip().strip('"')
    if not cleaned:
        return None
    if "," in cleaned and ".exe," in cleaned.lower():
        cleaned = cleaned.split(",", 1)[0].strip().strip('"')
    expanded = os.path.expandvars(cleaned)
    if ".exe" in expanded.lower():
        idx = expanded.lower().find(".exe")
        expanded = expanded[: idx + 4]
    else:
        return None
    path = Path(expanded)
    if not path.exists() or not path.is_file():
        return None
    if _is_disallowed_target(path.stem, str(path)):
        return None
    return str(path)


def _default_start_apps_query() -> list[dict[str, str]]:
    """Query installed Start Menu & Microsoft Store AppUserModelIDs via Get-StartApps."""
    ps_script = "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress"
    proc = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        shell=False,
        capture_output=True,
        text=True,
        timeout=12.0,
    )
    if proc.returncode != 0:
        err = (proc.stderr or "").strip() or f"exit code {proc.returncode}"
        raise RuntimeError(f"Get-StartApps failed: {err}")
    stdout = (proc.stdout or "").strip()
    if not stdout:
        return []
    parsed = json.loads(stdout)
    if isinstance(parsed, dict):
        parsed = [parsed]
    if not isinstance(parsed, list):
        return []
    return [
        {"Name": str(item.get("Name", "")), "AppID": str(item.get("AppID", ""))}
        for item in parsed
        if isinstance(item, dict)
    ]


def _default_shortcut_resolver(shortcut_paths: list[Path]) -> list[tuple[str, str]]:
    """Resolve .lnk shortcut target executables via WScript.Shell without executing them."""
    if comtypes is None or not shortcut_paths:
        return []
    resolved: list[tuple[str, str]] = []
    initialized = False
    try:
        comtypes.CoInitialize()
        initialized = True
    except Exception:
        initialized = False
    try:
        shell_obj = comtypes.client.CreateObject("WScript.Shell", dynamic=True)
        for lnk in shortcut_paths:
            try:
                sc = shell_obj.CreateShortcut(str(lnk))
                target = str(getattr(sc, "TargetPath", "") or "").strip()
                if target:
                    resolved.append((lnk.stem, target))
            except Exception:
                continue
    finally:
        if initialized:
            try:
                comtypes.CoUninitialize()
            except Exception:
                pass
    return resolved


def _discover_builtin_apps() -> list[DiscoveredApp]:
    apps: list[DiscoveredApp] = []
    for alias, (display, cmd) in _BUILTIN_APPS.items():
        if not is_blocked_executable(cmd[0]):
            apps.append(
                DiscoveredApp(
                    key=alias,
                    display_name=display,
                    command=tuple(cmd),
                    source="builtin",
                    target_exe=cmd[0],
                )
            )
    return apps


def _discover_known_browsers() -> list[DiscoveredApp]:
    apps: list[DiscoveredApp] = []
    for key, (display, paths) in _KNOWN_BROWSER_PATHS.items():
        for candidate in paths:
            if candidate and Path(candidate).is_file():
                apps.append(
                    DiscoveredApp(
                        key=key,
                        display_name=display,
                        command=(candidate,),
                        source="browser_path",
                        target_exe=candidate,
                    )
                )
                break
    return apps


def _discover_start_apps(
    query_fn: Callable[[], list[dict[str, str]]] | None = None,
) -> tuple[list[DiscoveredApp], str | None]:
    runner = query_fn or _default_start_apps_query
    try:
        entries = runner()
    except Exception as exc:
        return [], f"Get-StartApps unavailable: {exc}"

    apps: list[DiscoveredApp] = []
    for entry in entries:
        name = str(entry.get("Name", "")).strip()
        app_id = str(entry.get("AppID", "")).strip()
        if not name or not app_id:
            continue
        if _is_disallowed_target(name, app_id):
            continue
        if not _SAFE_APP_ID_RE.match(app_id):
            continue
        apps.append(
            DiscoveredApp(
                key=normalize_app_name(name),
                display_name=name,
                command=("explorer.exe", f"shell:AppsFolder\\{app_id}"),
                source="start_apps",
                app_id=app_id,
            )
        )
    return apps, None


def _discover_start_menu_shortcuts(
    shortcut_roots: Iterable[Path] | None = None,
    resolver_fn: Callable[[list[Path]], list[tuple[str, str]]] | None = None,
) -> tuple[list[DiscoveredApp], str | None]:
    if shortcut_roots is None:
        roots = [
            Path(os.path.expandvars(r"%ProgramData%\Microsoft\Windows\Start Menu\Programs")),
            Path(os.path.expandvars(r"%APPDATA%\Microsoft\Windows\Start Menu\Programs")),
        ]
    else:
        roots = [Path(r) for r in shortcut_roots]

    lnk_files: list[Path] = []
    for root in roots:
        if not root.exists() or not root.is_dir() or _is_reparse_or_symlink(root):
            continue
        try:
            for dirpath, dirnames, filenames in os.walk(root):
                dir_p = Path(dirpath)
                depth = len(dir_p.relative_to(root).parts)
                if depth >= 4:
                    dirnames[:] = []
                else:
                    dirnames[:] = [d for d in dirnames if not _is_reparse_or_symlink(dir_p / d)]
                for fname in filenames:
                    if fname.lower().endswith(".lnk"):
                        lnk_files.append(dir_p / fname)
                        if len(lnk_files) >= 300:
                            break
                if len(lnk_files) >= 300:
                    break
        except OSError:
            continue

    resolver = resolver_fn or _default_shortcut_resolver
    try:
        pairs = resolver(lnk_files)
    except Exception as exc:
        return [], f"Start Menu shortcut resolution failed: {exc}"

    apps: list[DiscoveredApp] = []
    for name, target in pairs:
        exe_path = _clean_registry_exe(target)
        if not exe_path:
            continue
        if _is_disallowed_target(name, exe_path):
            continue
        apps.append(
            DiscoveredApp(
                key=normalize_app_name(name),
                display_name=name.strip(),
                command=(exe_path,),
                source="start_menu",
                target_exe=exe_path,
            )
        )
    return apps, None


def _discover_registry_apps() -> tuple[list[DiscoveredApp], str | None]:
    if winreg is None:
        return [], None

    apps: list[DiscoveredApp] = []
    # 1. App Paths
    app_paths_key = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        try:
            with winreg.OpenKey(hive, app_paths_key) as root_key:
                index = 0
                while True:
                    try:
                        sub_name = winreg.EnumKey(root_key, index)
                        index += 1
                    except OSError:
                        break
                    if is_blocked_executable(sub_name):
                        continue
                    try:
                        with winreg.OpenKey(root_key, sub_name) as sub_key:
                            raw_val, _ = winreg.QueryValueEx(sub_key, None)
                    except OSError:
                        continue
                    if not isinstance(raw_val, str):
                        continue
                    exe_path = _clean_registry_exe(raw_val)
                    if not exe_path:
                        continue
                    stem = Path(sub_name).stem
                    apps.append(
                        DiscoveredApp(
                            key=normalize_app_name(stem),
                            display_name=Path(exe_path).stem,
                            command=(exe_path,),
                            source="registry_app_paths",
                            target_exe=exe_path,
                        )
                    )
        except OSError:
            continue

    # 2. Uninstall registry entries (DisplayName + DisplayIcon / InstallLocation)
    uninstall_paths = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
    )
    for hive, sub_path in uninstall_paths:
        try:
            with winreg.OpenKey(hive, sub_path) as root_key:
                index = 0
                while True:
                    try:
                        sub_name = winreg.EnumKey(root_key, index)
                        index += 1
                    except OSError:
                        break
                    try:
                        with winreg.OpenKey(root_key, sub_name) as entry_key:
                            display_name, _ = winreg.QueryValueEx(entry_key, "DisplayName")
                            if not isinstance(display_name, str) or not display_name.strip():
                                continue
                            display_name = display_name.strip()
                            if any(t in display_name.lower() for t in ("redistributable", "runtime", "sdk", "driver", "update")):
                                continue
                            exe_path: str | None = None
                            try:
                                icon_val, _ = winreg.QueryValueEx(entry_key, "DisplayIcon")
                                if isinstance(icon_val, str):
                                    exe_path = _clean_registry_exe(icon_val)
                            except OSError:
                                exe_path = None
                            if exe_path is None:
                                try:
                                    loc_val, _ = winreg.QueryValueEx(entry_key, "InstallLocation")
                                    if isinstance(loc_val, str) and loc_val.strip():
                                        loc = Path(os.path.expandvars(loc_val.strip().strip('"')))
                                        if loc.is_dir():
                                            exe_path = _pick_main_exe_in_dir(loc, display_name)
                                except OSError:
                                    exe_path = None
                            if exe_path and not _is_disallowed_target(display_name, exe_path):
                                apps.append(
                                    DiscoveredApp(
                                        key=normalize_app_name(display_name),
                                        display_name=display_name,
                                        command=(exe_path,),
                                        source="registry_uninstall",
                                        target_exe=exe_path,
                                    )
                                )
                    except OSError:
                        continue
        except OSError:
            continue

    return apps, None


def _pick_main_exe_in_dir(folder: Path, hint_name: str = "") -> str | None:
    """Pick the most likely primary application .exe inside an install folder."""
    try:
        exes = [
            p
            for p in folder.iterdir()
            if p.is_file()
            and p.suffix.lower() == ".exe"
            and not _is_disallowed_target(p.stem, str(p))
            and not any(term in p.stem.lower() for term in _UNINSTALL_HELPER_TERMS)
        ]
    except OSError:
        return None
    if not exes:
        return None
    hint_norm = normalize_app_name(hint_name)
    for exe in exes:
        if hint_norm and normalize_app_name(exe.stem) in hint_norm:
            return str(exe)
    return str(exes[0])


def _discover_custom_dirs(custom_dirs: Iterable[Path] = ()) -> tuple[list[DiscoveredApp], str | None]:
    """Scan custom application directories (and LocalAppData\\Programs) shallowly for .exe apps."""
    roots = [Path(d) for d in custom_dirs]
    local_programs = Path(os.path.expandvars(r"%LOCALAPPDATA%\Programs"))
    if local_programs.exists() and local_programs not in roots:
        roots.append(local_programs)

    apps: list[DiscoveredApp] = []
    for root in roots:
        if not root.exists() or not root.is_dir() or _is_reparse_or_symlink(root):
            continue
        try:
            for dirpath, dirnames, filenames in os.walk(root):
                dir_p = Path(dirpath)
                depth = len(dir_p.relative_to(root).parts)
                if depth >= 2:
                    dirnames[:] = []
                else:
                    dirnames[:] = [d for d in dirnames if not _is_reparse_or_symlink(dir_p / d)]
                for fname in filenames:
                    if not fname.lower().endswith(".exe"):
                        continue
                    exe_path = dir_p / fname
                    stem_l = exe_path.stem.lower()
                    if any(term in stem_l for term in _UNINSTALL_HELPER_TERMS):
                        continue
                    if _is_disallowed_target(exe_path.stem, str(exe_path)):
                        continue
                    apps.append(
                        DiscoveredApp(
                            key=normalize_app_name(exe_path.stem),
                            display_name=exe_path.stem,
                            command=(str(exe_path),),
                            source="custom_dir",
                            target_exe=str(exe_path),
                        )
                    )
                    if len(apps) >= 200:
                        return apps, None
        except OSError:
            continue
    return apps, None


def discover_windows_apps_snapshot(
    *,
    app_dirs: Iterable[Path] = (),
    start_apps_query_fn: Callable[[], list[dict[str, str]]] | None = None,
    shortcut_roots: Iterable[Path] | None = None,
    shortcut_resolver_fn: Callable[[list[Path]], list[tuple[str, str]]] | None = None,
    include_registry: bool = True,
) -> DiscoverySnapshot:
    """Discover installed Windows apps across Store/StartApps, Start Menu, Registry, and Custom Dirs."""
    collected: list[DiscoveredApp] = []
    errors: list[str] = []

    collected.extend(_discover_builtin_apps())
    collected.extend(_discover_known_browsers())

    sa_apps, sa_err = _discover_start_apps(start_apps_query_fn)
    collected.extend(sa_apps)
    if sa_err:
        errors.append(sa_err)

    sm_apps, sm_err = _discover_start_menu_shortcuts(shortcut_roots, shortcut_resolver_fn)
    collected.extend(sm_apps)
    if sm_err:
        errors.append(sm_err)

    if include_registry:
        reg_apps, reg_err = _discover_registry_apps()
        collected.extend(reg_apps)
        if reg_err:
            errors.append(reg_err)

    dir_apps, dir_err = _discover_custom_dirs(app_dirs)
    collected.extend(dir_apps)
    if dir_err:
        errors.append(dir_err)

    # Deduplicate keeping highest-priority source for identical normalized name + command.
    best_by_pair: dict[tuple[str, tuple[str, ...]], DiscoveredApp] = {}
    for app in collected:
        pair = (normalize_app_name(app.display_name), app.command)
        prior = best_by_pair.get(pair)
        if prior is None or _SOURCE_PRIORITY.get(app.source, 0) > _SOURCE_PRIORITY.get(prior.source, 0):
            best_by_pair[pair] = app

    return DiscoverySnapshot(
        apps=tuple(best_by_pair.values()),
        errors=tuple(errors),
        refreshed_at=time.monotonic(),
    )


def discover_windows_apps() -> dict[str, DiscoveredApp]:
    """Legacy dictionary view of discovered Windows applications."""
    snap = discover_windows_apps_snapshot()
    out: dict[str, DiscoveredApp] = {}
    for app in snap.apps:
        key = app.key or normalize_app_name(app.display_name)
        prior = out.get(key)
        if prior is None or _SOURCE_PRIORITY.get(app.source, 0) > _SOURCE_PRIORITY.get(prior.source, 0):
            out[key] = app
    return out


class AppDiscoveryCache:
    """Thread-safe application discovery cache with TTL expiry and miss-triggered refresh."""

    def __init__(
        self,
        snapshot_fn: Callable[[], DiscoverySnapshot],
        *,
        ttl_seconds: float = 300.0,
        min_refresh_interval_seconds: float = 5.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._snapshot_fn = snapshot_fn
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self.min_refresh_interval_seconds = max(0.0, float(min_refresh_interval_seconds))
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._snapshot: DiscoverySnapshot | None = None

    def get_snapshot(self, *, force_refresh: bool = False) -> DiscoverySnapshot:
        """Return cached snapshot or refresh if missing, expired, or forced."""
        with self._lock:
            now = self._clock()
            if (
                not force_refresh
                and self._snapshot is not None
                and self.ttl_seconds > 0
                and (now - self._snapshot.refreshed_at) < self.ttl_seconds
            ):
                return self._snapshot

            if (
                force_refresh
                and self._snapshot is not None
                and (now - self._snapshot.refreshed_at) < self.min_refresh_interval_seconds
            ):
                return self._snapshot

        fresh = self._snapshot_fn()
        with self._lock:
            self._snapshot = DiscoverySnapshot(
                apps=fresh.apps,
                errors=fresh.errors,
                refreshed_at=self._clock(),
            )
            return self._snapshot


def _score_app_match(query_norm: str, app: DiscoveredApp) -> tuple[int, float, int]:
    """Score how closely `app` matches `query_norm`: (match_tier, fuzzy_ratio, source_priority)."""
    name_norm = normalize_app_name(app.display_name)
    key_norm = normalize_app_name(app.key)
    src_prio = _SOURCE_PRIORITY.get(app.source, 0)

    if query_norm == key_norm or query_norm == name_norm:
        return (5, 1.0, src_prio)

    alias_targets = _APP_ALIASES.get(query_norm, ())
    if name_norm in alias_targets or key_norm in alias_targets:
        return (4, 0.99, src_prio)

    tokens = name_norm.split()
    if query_norm in tokens or name_norm.startswith(query_norm + " ") or key_norm.startswith(query_norm + " "):
        return (3, 0.95, src_prio)

    if len(query_norm) >= 3 and (query_norm in name_norm or query_norm in key_norm):
        return (2, 0.85, src_prio)

    ratio_full = max(
        SequenceMatcher(None, query_norm, name_norm).ratio(),
        SequenceMatcher(None, query_norm, key_norm).ratio(),
    )
    ratio_words = max(
        (SequenceMatcher(None, query_norm, tok).ratio() for tok in tokens),
        default=0.0,
    )
    best_ratio = max(ratio_full, ratio_words)
    if len(query_norm) >= 4 and best_ratio >= 0.74:
        return (1, best_ratio, src_prio)

    return (0, best_ratio, src_prio)


def match_discovered_app(
    query: str,
    apps: Iterable[DiscoveredApp],
) -> tuple[DiscoveredApp | None, list[DiscoveredApp]]:
    """Find the best matching DiscoveredApp using exact, alias, substring, and fuzzy matching."""
    query_norm = normalize_app_name(query)
    if not query_norm:
        return None, []

    scored: list[tuple[tuple[int, float, int], DiscoveredApp]] = []
    for app in apps:
        if is_blocked_executable(app.command[0]):
            continue
        score = _score_app_match(query_norm, app)
        if score[0] > 0:
            scored.append((score, app))

    if not scored:
        return None, []

    scored.sort(key=lambda item: item[0], reverse=True)
    best_app = scored[0][1]
    seen_cmds: set[tuple[str, ...]] = set()
    candidates: list[DiscoveredApp] = []
    for _, app in scored:
        if app.command not in seen_cmds:
            seen_cmds.add(app.command)
            candidates.append(app)
        if len(candidates) >= 5:
            break
    return best_app, candidates


def lookup_official_web_url(query: str) -> str | None:
    """Return an official HTTPS web app URL for a requested application if known."""
    norm = normalize_app_name(query)
    if not norm:
        return None
    if norm in OFFICIAL_WEB_APPS:
        return OFFICIAL_WEB_APPS[norm]
    for alias in _APP_ALIASES.get(norm, ()):
        if alias in OFFICIAL_WEB_APPS:
            return OFFICIAL_WEB_APPS[alias]
    best_url: str | None = None
    best_score = 0.0
    for key, url in OFFICIAL_WEB_APPS.items():
        if key in norm or norm in key:
            return url
        ratio = SequenceMatcher(None, norm, key).ratio()
        if ratio >= 0.78 and ratio > best_score:
            best_score = ratio
            best_url = url
    return best_url


class Win32WindowBackend:
    """Safe Win32 user32 wrapper for enumerating and controlling visible windows."""

    SW_MINIMIZE = 6
    SW_MAXIMIZE = 3
    SW_RESTORE = 9
    WM_CLOSE = 0x0010

    def __init__(self) -> None:
        self._user32 = getattr(ctypes, "windll", None)
        if self._user32 is not None:
            self._user32 = self._user32.user32

    def list_windows(self) -> list[WindowInfo]:
        """Return currently visible top-level desktop windows with non-empty titles."""
        if self._user32 is None:
            return []

        user32 = self._user32
        windows: list[WindowInfo] = []
        enum_proc_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def _callback(hwnd: int, _lparam: int) -> bool:
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length <= 0:
                return True
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            title = buf.value.strip()
            if not title:
                return True

            pid_val = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
            pid = int(pid_val.value)
            proc_name = ""
            if psutil is not None and pid > 0:
                try:
                    proc_name = psutil.Process(pid).name()
                except Exception:
                    proc_name = ""

            windows.append(
                WindowInfo(
                    hwnd=int(hwnd),
                    pid=pid,
                    title=title,
                    process_name=proc_name,
                    is_minimized=bool(user32.IsIconic(hwnd)),
                    is_maximized=bool(user32.IsZoomed(hwnd)),
                )
            )
            return True

        cb = enum_proc_type(_callback)
        user32.EnumWindows(cb, 0)
        return windows

    def get_foreground_hwnd(self) -> int:
        if self._user32 is None:
            return 0
        return int(self._user32.GetForegroundWindow())

    def focus_window(self, hwnd: int) -> bool:
        if self._user32 is None:
            return False
        if self._user32.IsIconic(hwnd):
            self._user32.ShowWindow(hwnd, self.SW_RESTORE)
        return bool(self._user32.SetForegroundWindow(hwnd))

    def minimize_window(self, hwnd: int) -> bool:
        if self._user32 is None:
            return False
        self._user32.ShowWindow(hwnd, self.SW_MINIMIZE)
        return bool(self._user32.IsIconic(hwnd))

    def maximize_window(self, hwnd: int) -> bool:
        if self._user32 is None:
            return False
        self._user32.ShowWindow(hwnd, self.SW_MAXIMIZE)
        return bool(self._user32.IsZoomed(hwnd))

    def restore_window(self, hwnd: int) -> bool:
        if self._user32 is None:
            return False
        self._user32.ShowWindow(hwnd, self.SW_RESTORE)
        return not bool(self._user32.IsIconic(hwnd))

    def close_window(self, hwnd: int) -> bool:
        if self._user32 is None:
            return False
        return bool(self._user32.PostMessageW(hwnd, self.WM_CLOSE, 0, 0))


def _default_process_launcher(command: list[str]) -> int | None:
    creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(
        subprocess, "CREATE_NEW_PROCESS_GROUP", 0
    )
    proc = subprocess.Popen(
        command,
        shell=False,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )
    return proc.pid


class WindowsAppManager:
    """Discovers, caches, matches, launches, verifies, and manages Windows desktop applications."""

    def __init__(
        self,
        *,
        app_dirs: Iterable[Path] = (),
        cache_ttl_seconds: float = 300.0,
        discovery_fn: Callable[[], dict[str, DiscoveredApp] | DiscoverySnapshot] | None = None,
        process_launcher: Callable[[list[str]], int | None] | None = None,
        window_backend: Any | None = None,
        verify_timeout_s: float = 2.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.app_dirs = tuple(app_dirs)
        self._process_launcher = process_launcher or _default_process_launcher
        self._window_backend = window_backend or Win32WindowBackend()
        self._verify_timeout_s = verify_timeout_s

        def _build_snapshot() -> DiscoverySnapshot:
            if discovery_fn is not None:
                res = discovery_fn()
                if isinstance(res, DiscoverySnapshot):
                    return res
                return DiscoverySnapshot(apps=tuple(res.values()), errors=(), refreshed_at=time.monotonic())
            return discover_windows_apps_snapshot(app_dirs=self.app_dirs)

        self.cache = AppDiscoveryCache(
            _build_snapshot,
            ttl_seconds=cache_ttl_seconds,
            clock=clock,
        )

    def warm_cache(self) -> DiscoverySnapshot:
        """Populate or refresh the application discovery cache."""
        return self.cache.get_snapshot(force_refresh=False)

    def validate_open_app(self, args: dict[str, Any]) -> dict[str, Any]:
        app_name = str(args["app_name"]).strip()
        if is_blocked_executable(app_name):
            raise PolicyError(
                "APP_NOT_ALLOWED",
                f"Refused '{app_name}': shell and system-admin executables are blocked.",
            )
        return {"app_name": app_name}

    def list_installed_apps(
        self,
        query: str = "",
        refresh: bool = False,
        *,
        action_id: str,
    ) -> ActionResult:
        """Return discovered safe desktop applications matching an optional query."""
        snapshot = self.cache.get_snapshot(force_refresh=bool(refresh))
        needle = query.strip()

        if needle:
            best, candidates = match_discovered_app(needle, snapshot.apps)
            if best is None and not refresh:
                snapshot = self.cache.get_snapshot(force_refresh=True)
                best, candidates = match_discovered_app(needle, snapshot.apps)
            selected = candidates
        else:
            seen_cmds: set[tuple[str, ...]] = set()
            selected = []
            for app in snapshot.apps:
                if app.command in seen_cmds:
                    continue
                seen_cmds.add(app.command)
                selected.append(app)
                if len(selected) >= 40:
                    break

        matches = [
            {
                "key": app.key,
                "name": app.display_name,
                "source": app.source,
                **({"app_id": app.app_id} if app.app_id else {}),
            }
            for app in selected
        ]
        matches.sort(key=lambda item: item["name"].lower())
        return ActionResult(
            action_id=action_id,
            tool_name="list_installed_apps",
            status="verified",
            ok=True,
            message=f"Found {len(matches)} installed applications" + (f" matching '{query}'." if needle else "."),
            evidence={"apps": matches, "discovery_errors": list(snapshot.errors)},
        )

    def _verify_launch(
        self,
        app: DiscoveredApp,
        pid: int | None,
        before_hwnds: set[int],
    ) -> tuple[bool, WindowInfo | None]:
        deadline = time.monotonic() + self._verify_timeout_s
        exe_stem = Path(app.target_exe or app.command[0]).stem.lower()
        disp_norm = normalize_app_name(app.display_name)
        disp_tokens = [tok for tok in disp_norm.split() if len(tok) >= 3]

        while True:
            try:
                windows = self._window_backend.list_windows()
            except Exception:
                windows = []

            # Prefer newly appeared windows first, then any matching visible window.
            ordered = sorted(windows, key=lambda w: w.hwnd not in before_hwnds, reverse=True)
            for win in ordered:
                if pid is not None and win.pid == pid and not app.app_id:
                    return True, win
                proc_norm = normalize_app_name(win.process_name)
                title_norm = normalize_app_name(win.title)
                if exe_stem and exe_stem != "explorer" and exe_stem in proc_norm:
                    return True, win
                if disp_norm and (disp_norm in title_norm or (disp_tokens and all(t in title_norm for t in disp_tokens))):
                    return True, win

            if time.monotonic() >= deadline:
                return False, None
            time.sleep(0.1)

    def open_app(self, app_name: str, *, action_id: str) -> ActionResult:
        """Discover, fuzzy-match, launch, and verify a Windows Store or Win32 application."""
        if is_blocked_executable(app_name):
            return ActionResult(
                action_id=action_id,
                tool_name="open_app",
                status="failed",
                ok=False,
                message=f"Refused '{app_name}': blocked executable.",
                error_code="APP_NOT_ALLOWED",
            )

        snapshot = self.cache.get_snapshot(force_refresh=False)
        app, _candidates = match_discovered_app(app_name, snapshot.apps)
        if app is None:
            # Automatic cache refresh on miss in case app was newly installed.
            snapshot = self.cache.get_snapshot(force_refresh=True)
            app, _candidates = match_discovered_app(app_name, snapshot.apps)

        if app is None:
            web_url = lookup_official_web_url(app_name)
            discovery_incomplete = len(snapshot.errors) > 0
            error_code = "APP_NOT_DISCOVERED" if discovery_incomplete else "APP_NOT_INSTALLED"
            if discovery_incomplete:
                msg = (
                    f"Could not discover '{app_name}' on this PC "
                    f"(some discovery sources reported issues: {'; '.join(snapshot.errors)})."
                )
            else:
                msg = (
                    f"'{app_name}' does not appear to be installed "
                    "(checked Microsoft Store StartApps, Start Menu shortcuts, Registry, and local app folders)."
                )
            evidence: dict[str, Any] = {
                "requested": app_name,
                "discovery_errors": list(snapshot.errors),
                "web_offer": web_url is not None,
            }
            if web_url is not None:
                evidence["official_web_url"] = web_url
                msg += f" Would you like me to open the official web version at {web_url}?"
            return ActionResult(
                action_id=action_id,
                tool_name="open_app",
                status="failed",
                ok=False,
                message=msg,
                evidence=evidence,
                error_code=error_code,
            )

        try:
            before_hwnds = {w.hwnd for w in self._window_backend.list_windows()}
        except Exception:
            before_hwnds = set()

        try:
            pid = self._process_launcher(list(app.command))
        except OSError as exc:
            web_url = lookup_official_web_url(app_name) or lookup_official_web_url(app.display_name)
            evidence = {
                "app": app.display_name,
                "source": app.source,
                "command": list(app.command),
                "web_offer": web_url is not None,
            }
            msg = f"Discovered {app.display_name} ({app.source}), but failed to launch it: {exc}."
            if web_url is not None:
                evidence["official_web_url"] = web_url
                msg += f" Would you like me to open the official web version at {web_url}?"
            return ActionResult(
                action_id=action_id,
                tool_name="open_app",
                status="failed",
                ok=False,
                message=msg,
                evidence=evidence,
                error_code="LAUNCH_FAILED",
            )

        verified, win = self._verify_launch(app, pid, before_hwnds)
        if verified and win is not None:
            return ActionResult(
                action_id=action_id,
                tool_name="open_app",
                status="verified",
                ok=True,
                message=f"Opened {app.display_name} and verified window '{win.title}'.",
                evidence={
                    "app": app.display_name,
                    "source": app.source,
                    "app_id": app.app_id,
                    "command": list(app.command),
                    "pid": win.pid or pid,
                    "window_title": win.title,
                    "window_verified": True,
                },
            )

        return ActionResult(
            action_id=action_id,
            tool_name="open_app",
            status="unverified",
            ok=True,
            message=(
                f"Launch attempted for {app.display_name} ({app.source})"
                + (f" (pid {pid})" if pid is not None else "")
                + "; window visibility is not independently verified."
            ),
            evidence={
                "app": app.display_name,
                "source": app.source,
                "app_id": app.app_id,
                "command": list(app.command),
                "pid": pid,
                "window_verified": False,
            },
        )

    def manage_window(
        self,
        action: str,
        target: str = "",
        confirmed: bool = False,
        *,
        action_id: str,
    ) -> ActionResult:
        """List, focus, minimize, maximize, restore, or safely close a visible window."""
        act = action.strip().lower()
        try:
            windows = self._window_backend.list_windows()
        except Exception as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="manage_window",
                status="failed",
                ok=False,
                message=f"Failed to enumerate desktop windows: {exc}",
                error_code="WINDOW_QUERY_FAILED",
            )

        if act == "list":
            summary = [
                {
                    "title": w.title,
                    "process": w.process_name,
                    "minimized": w.is_minimized,
                    "maximized": w.is_maximized,
                }
                for w in windows[:25]
            ]
            return ActionResult(
                action_id=action_id,
                tool_name="manage_window",
                status="verified",
                ok=True,
                message=f"Found {len(windows)} visible windows.",
                evidence={"windows": summary},
            )

        needle = target.strip().lower()
        if not needle:
            return ActionResult(
                action_id=action_id,
                tool_name="manage_window",
                status="failed",
                ok=False,
                message=f"manage_window action '{act}' requires a non-empty 'target' app or title.",
                error_code="INVALID_ARGUMENT",
            )

        matched = [
            w
            for w in windows
            if needle in w.title.lower() or needle in w.process_name.lower()
        ]
        if not matched:
            return ActionResult(
                action_id=action_id,
                tool_name="manage_window",
                status="failed",
                ok=False,
                message=f"No visible window matching '{target}' was found.",
                error_code="WINDOW_NOT_FOUND",
            )

        win = matched[0]
        if act == "close" and not confirmed:
            return ActionResult(
                action_id=action_id,
                tool_name="manage_window",
                status="approval_required",
                ok=False,
                message=(
                    f"Confirmation required before closing window '{win.title}' "
                    f"({win.process_name or 'unknown process'}). Ask the user to confirm."
                ),
                evidence={"window_title": win.title, "process": win.process_name, "hwnd": win.hwnd},
                error_code="CONFIRMATION_REQUIRED",
            )

        ok = False
        if act == "focus":
            ok = bool(self._window_backend.focus_window(win.hwnd))
        elif act == "minimize":
            ok = bool(self._window_backend.minimize_window(win.hwnd))
        elif act == "maximize":
            ok = bool(self._window_backend.maximize_window(win.hwnd))
        elif act == "restore":
            ok = bool(self._window_backend.restore_window(win.hwnd))
        elif act == "close":
            sent = bool(self._window_backend.close_window(win.hwnd))
            if sent:
                time.sleep(0.25)
                remaining = {w.hwnd for w in self._window_backend.list_windows()}
                ok = win.hwnd not in remaining
            else:
                ok = False
        else:
            return ActionResult(
                action_id=action_id,
                tool_name="manage_window",
                status="failed",
                ok=False,
                message=f"Unsupported window action '{action}'.",
                error_code="INVALID_ARGUMENT",
            )

        if ok:
            return ActionResult(
                action_id=action_id,
                tool_name="manage_window",
                status="verified",
                ok=True,
                message=f"Performed '{act}' on window '{win.title}'.",
                evidence={"action": act, "window_title": win.title, "process": win.process_name},
            )

        return ActionResult(
            action_id=action_id,
            tool_name="manage_window",
            status="unverified",
            ok=True,
            message=f"Sent '{act}' request to '{win.title}', but postcondition could not be confirmed.",
            evidence={"action": act, "window_title": win.title, "process": win.process_name},
        )
