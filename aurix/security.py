"""Independent security policy, path canonicalization, and tool allowlisting."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat
from typing import Any, Iterable
from urllib.parse import urlparse


class PolicyError(Exception):
    """Raised when a tool request violates policy or parameter constraints."""

    def __init__(self, error_code: str, message: str) -> None:
        super().__init__(message)
        self.error_code = error_code
        self.message = message


ALLOWED_TOOLS: frozenset[str] = frozenset({"open_app", "get_local_time", "create_note"})

APP_ALLOWLIST: dict[str, tuple[str, list[str]]] = {
    "notepad": ("Notepad", ["notepad.exe"]),
    "notepad.exe": ("Notepad", ["notepad.exe"]),
    "calculator": ("Calculator", ["calc.exe"]),
    "calc": ("Calculator", ["calc.exe"]),
    "calc.exe": ("Calculator", ["calc.exe"]),
    "explorer": ("File Explorer", ["explorer.exe"]),
    "file explorer": ("File Explorer", ["explorer.exe"]),
    "file_explorer": ("File Explorer", ["explorer.exe"]),
    "explorer.exe": ("File Explorer", ["explorer.exe"]),
}

WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

_INVALID_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_MAX_TITLE_LENGTH = 120
_MAX_NOTE_BYTES = 100_000

BLOCKED_EXECUTABLES: frozenset[str] = frozenset(
    {
        "cmd",
        "cmd.exe",
        "powershell",
        "powershell.exe",
        "pwsh",
        "pwsh.exe",
        "wscript",
        "wscript.exe",
        "cscript",
        "cscript.exe",
        "mshta",
        "mshta.exe",
        "regedit",
        "regedit.exe",
        "reg",
        "reg.exe",
        "rundll32",
        "rundll32.exe",
        "msiexec",
        "msiexec.exe",
        "diskpart",
        "diskpart.exe",
        "format",
        "format.com",
        "taskkill",
        "taskkill.exe",
        "schtasks",
        "schtasks.exe",
        "sc",
        "sc.exe",
        "net",
        "net.exe",
        "wsl",
        "wsl.exe",
        "bash",
        "bash.exe",
        "mmc",
        "mmc.exe",
    }
)

APPROVED_FOLDER_NAMES: frozenset[str] = frozenset(
    {"workspace", "desktop", "documents", "downloads", "pictures", "music", "videos"}
)


def is_blocked_executable(name_or_path: str) -> bool:
    """Return True if the executable matches a blocked shell/admin binary."""
    raw = str(name_or_path).strip().lower()
    base = Path(raw).name.lower()
    stem = Path(raw).stem.lower()
    return raw in BLOCKED_EXECUTABLES or base in BLOCKED_EXECUTABLES or stem in BLOCKED_EXECUTABLES


def validate_http_url(url: str) -> str:
    """Validate that a URL uses http/https with a host and no control characters."""
    if not isinstance(url, str) or not url.strip():
        raise PolicyError("INVALID_URL", "URL must be a non-empty string.")
    cleaned = url.strip()
    if any(ord(ch) < 32 for ch in cleaned):
        raise PolicyError("INVALID_URL", "URL contains control characters.")
    if "://" not in cleaned and not cleaned.lower().startswith(("http:", "https:", "file:", "javascript:", "data:")):
        cleaned = f"https://{cleaned}"

    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"}:
        raise PolicyError(
            "DISALLOWED_URL_SCHEME",
            f"Only http:// and https:// URLs are allowed (got '{parsed.scheme}').",
        )
    if not parsed.netloc:
        raise PolicyError("INVALID_URL", "URL must include a valid host.")
    return cleaned


def sanitize_untrusted_text(text: str, *, max_chars: int = 1200) -> str:
    """Truncate and wrap external webpage/file text as untrusted data."""
    collapsed = " ".join((text or "").split())
    if len(collapsed) > max_chars:
        collapsed = collapsed[:max_chars].rstrip() + "..."
    return f"[UNTRUSTED_DATA] {collapsed}"


def get_authorized_folders(
    workspace_dir: Path,
    extra_dirs: Iterable[Path] = (),
) -> dict[str, Path]:
    """Return mapping of normalized authorized folder names to real paths."""
    home = Path.home()
    folders: dict[str, Path] = {
        "workspace": Path(os.path.abspath(os.fspath(workspace_dir))),
        "desktop": home / "Desktop",
        "documents": home / "Documents",
        "downloads": home / "Downloads",
        "pictures": home / "Pictures",
        "music": home / "Music",
        "videos": home / "Videos",
    }
    for idx, extra in enumerate(extra_dirs):
        resolved = Path(os.path.abspath(os.fspath(extra)))
        folders[f"custom_{idx}"] = resolved
        folders[resolved.name.lower()] = resolved
    return folders


def resolve_authorized_folder(
    folder: str,
    workspace_dir: Path,
    extra_dirs: Iterable[Path] = (),
) -> Path:
    """Resolve an approved folder alias or authorized path safely without symlink escapes."""
    if not isinstance(folder, str) or not folder.strip():
        raise PolicyError("INVALID_ARGUMENT", "Folder name must be a non-empty string.")
    cleaned = folder.strip()
    key = cleaned.lower()
    if key in {"my downloads", "downloads folder"}:
        key = "downloads"
    elif key in {"my documents", "documents folder"}:
        key = "documents"
    elif key in {"my desktop", "desktop folder"}:
        key = "desktop"

    roots = get_authorized_folders(workspace_dir, extra_dirs)
    if key in roots:
        target = roots[key]
        if key == "workspace":
            target.mkdir(parents=True, exist_ok=True)
        if _is_reparse_or_symlink(target):
            raise PolicyError("JUNCTION_ESCAPE", f"Folder '{key}' cannot be a symlink or junction.")
        if not target.exists() or not target.is_dir():
            raise PolicyError("FOLDER_NOT_FOUND", f"Authorized folder '{key}' does not exist on disk.")
        return Path(os.path.realpath(target))

    # Allow explicit path ONLY if it resolves strictly inside one of the authorized roots.
    candidate_abs = Path(os.path.abspath(os.fspath(Path(cleaned).expanduser())))
    if _is_reparse_or_symlink(candidate_abs):
        raise PolicyError("JUNCTION_ESCAPE", "Target folder cannot be a symlink or junction.")
    if not candidate_abs.exists() or not candidate_abs.is_dir():
        raise PolicyError(
            "FOLDER_NOT_AUTHORIZED",
            f"Folder '{folder}' is not an authorized directory ({', '.join(sorted(APPROVED_FOLDER_NAMES))}).",
        )
    candidate_real = Path(os.path.realpath(candidate_abs))
    norm_cand = os.path.normcase(str(candidate_real))

    for root in roots.values():
        if not root.exists():
            continue
        root_real = Path(os.path.realpath(root))
        norm_root = os.path.normcase(str(root_real))
        try:
            if os.path.commonpath([norm_root, norm_cand]) == norm_root:
                return candidate_real
        except ValueError:
            continue

    raise PolicyError(
        "FOLDER_NOT_AUTHORIZED",
        f"Folder '{folder}' is outside authorized directories.",
    )


def _is_reparse_or_symlink(path: Path) -> bool:
    """Return True if path exists and is a symlink or Windows reparse point (junction)."""
    try:
        if path.is_symlink():
            return True
        st = os.lstat(path)
    except FileNotFoundError:
        return False
    except OSError:
        return True

    if stat.S_ISLNK(st.st_mode):
        return True
    file_attrs = getattr(st, "st_file_attributes", 0)
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x0400)
    return bool(file_attrs & reparse_flag)


def validate_note_title(title: str) -> str:
    """Validate and normalize a note title into a safe .txt filename."""
    if not isinstance(title, str):
        raise PolicyError("INVALID_ARGUMENT", "Note title must be a string.")

    cleaned = title.strip()
    if not cleaned:
        raise PolicyError("INVALID_TITLE", "Note title cannot be empty.")
    if len(cleaned) > _MAX_TITLE_LENGTH:
        raise PolicyError(
            "INVALID_TITLE",
            f"Note title exceeds maximum length of {_MAX_TITLE_LENGTH} characters.",
        )
    if ".." in cleaned or "/" in cleaned or "\\" in cleaned:
        raise PolicyError("PATH_TRAVERSAL", "Note title must not contain path separators or '..'.")
    if _INVALID_FILENAME_CHARS.search(cleaned):
        raise PolicyError("INVALID_TITLE", "Note title contains disallowed filename characters.")
    if cleaned.endswith(".") or cleaned.endswith(" "):
        raise PolicyError("INVALID_TITLE", "Note title cannot end with a dot or space.")

    filename = cleaned if cleaned.lower().endswith(".txt") else f"{cleaned}.txt"
    stem = filename[:-4].strip()
    if not stem or stem.endswith("."):
        raise PolicyError("INVALID_TITLE", "Note title cannot be empty or end with a dot.")
    if stem.upper() in WINDOWS_RESERVED_NAMES or cleaned.upper() in WINDOWS_RESERVED_NAMES:
        raise PolicyError("RESERVED_NAME", f"'{cleaned}' is a reserved Windows device name.")

    return filename


def resolve_workspace_path(workspace_dir: Path, filename: str) -> Path:
    """Canonicalize workspace_dir and filename, refusing symlinks, junctions, and escapes."""
    if Path(filename).is_absolute() or filename in {"", ".", ".."}:
        raise PolicyError("PATH_TRAVERSAL", "Relative safe filename required inside workspace.")
    if "/" in filename or "\\" in filename:
        raise PolicyError("PATH_TRAVERSAL", "Subdirectory or path separators are not permitted.")

    workspace_abs = Path(os.path.abspath(os.fspath(workspace_dir)))
    if workspace_abs.exists() and _is_reparse_or_symlink(workspace_abs):
        raise PolicyError(
            "JUNCTION_ESCAPE",
            "Workspace root cannot be a symlink or Windows junction.",
        )

    workspace_abs.mkdir(parents=True, exist_ok=True)
    # Walk parents up to workspace root is not strictly needed since filename has no separators,
    # but check canonical resolution for defense in depth.
    workspace_real = Path(os.path.realpath(workspace_abs))
    if _is_reparse_or_symlink(workspace_abs):
        raise PolicyError(
            "JUNCTION_ESCAPE",
            "Workspace root cannot be a symlink or Windows junction.",
        )

    candidate = workspace_real / filename
    if candidate.exists() and _is_reparse_or_symlink(candidate):
        raise PolicyError(
            "JUNCTION_ESCAPE",
            "Target note path cannot be a symlink or Windows junction.",
        )

    candidate_real = Path(os.path.realpath(candidate))
    norm_base = os.path.normcase(str(workspace_real))
    norm_target = os.path.normcase(str(candidate_real))
    try:
        common = os.path.commonpath([norm_base, norm_target])
    except ValueError as exc:
        raise PolicyError("PATH_TRAVERSAL", "Target path resolves outside workspace.") from exc

    if common != norm_base or candidate_real.parent != workspace_real:
        raise PolicyError("PATH_TRAVERSAL", "Target path escapes the approved workspace.")

    return candidate_real


def redact_secrets(text: str, secrets: Iterable[str]) -> str:
    """Replace non-empty secret substrings in text with [REDACTED]."""
    result = text
    for secret in secrets:
        if secret and len(secret) >= 4:
            result = result.replace(secret, "[REDACTED]")
    return result


@dataclass(frozen=True, slots=True)
class ValidatedToolCall:
    """Typed, policy-checked tool request."""

    name: str
    args: dict[str, Any]


class ActionPolicy:
    """Independent policy validator for model-requested tools."""

    def __init__(self, registry: Any | None = None) -> None:
        self._registry = registry

    def attach_registry(self, registry: Any) -> None:
        """Attach a ToolRegistry so policy validates dynamic registered tools uniformly."""
        self._registry = registry

    def validate_tool_call(self, name: str, args: dict[str, Any] | None) -> ValidatedToolCall:
        """Validate tool name, argument types, and parameter bounds."""
        if self._registry is not None:
            return self._registry.validate_call(name, args)

        if not isinstance(name, str) or name not in ALLOWED_TOOLS:
            raise PolicyError("UNKNOWN_TOOL", f"Tool '{name}' is not in the approved allowlist.")

        if args is None:
            parsed_args: dict[str, Any] = {}
        elif isinstance(args, dict):
            parsed_args = dict(args)
        else:
            raise PolicyError("INVALID_ARGUMENT", "Tool arguments must be a dictionary.")

        if name == "get_local_time":
            unexpected = set(parsed_args)
            if unexpected:
                raise PolicyError(
                    "INVALID_ARGUMENT",
                    f"Unexpected arguments for get_local_time: {sorted(unexpected)}",
                )
            return ValidatedToolCall(name=name, args={})

        if name == "open_app":
            unexpected = set(parsed_args) - {"app_name"}
            if unexpected:
                raise PolicyError(
                    "INVALID_ARGUMENT",
                    f"Unexpected arguments for open_app: {sorted(unexpected)}",
                )
            app_name = parsed_args.get("app_name")
            if not isinstance(app_name, str) or not app_name.strip():
                raise PolicyError("INVALID_ARGUMENT", "open_app requires a non-empty 'app_name'.")
            normalized = app_name.strip().lower()
            if normalized not in APP_ALLOWLIST:
                raise PolicyError(
                    "APP_NOT_ALLOWED",
                    f"Application '{app_name}' is not in the approved allowlist (Notepad, Calculator, File Explorer).",
                )
            return ValidatedToolCall(name=name, args={"app_name": normalized})

        if name == "create_note":
            unexpected = set(parsed_args) - {"title", "content"}
            if unexpected:
                raise PolicyError(
                    "INVALID_ARGUMENT",
                    f"Unexpected arguments for create_note: {sorted(unexpected)}",
                )
            title = parsed_args.get("title")
            content = parsed_args.get("content")
            if not isinstance(title, str):
                raise PolicyError("INVALID_ARGUMENT", "create_note requires string 'title'.")
            if not isinstance(content, str):
                raise PolicyError("INVALID_ARGUMENT", "create_note requires string 'content'.")
            if len(content.encode("utf-8")) > _MAX_NOTE_BYTES:
                raise PolicyError(
                    "CONTENT_TOO_LARGE",
                    f"Note content exceeds {_MAX_NOTE_BYTES} UTF-8 bytes.",
                )
            filename = validate_note_title(title)
            return ValidatedToolCall(
                name=name,
                args={"title": title.strip(), "filename": filename, "content": content},
            )

        raise PolicyError("UNKNOWN_TOOL", f"Unhandled tool '{name}'.")
