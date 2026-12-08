"""Safe authorized document reading, creation, and PowerPoint presentation generation."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any, Callable, Iterable

try:
    from docx import Document as DocxDocument
except ImportError:  # pragma: no cover - optional fallback
    DocxDocument = None  # type: ignore[assignment]

try:
    from pptx import Presentation
except ImportError:  # pragma: no cover - optional fallback
    Presentation = None  # type: ignore[assignment]

try:
    from pypdf import PdfReader
except ImportError:  # pragma: no cover - optional fallback
    PdfReader = None  # type: ignore[assignment]

from aurix.actions import ActionResult
from aurix.security import (
    PolicyError,
    _is_reparse_or_symlink,
    resolve_authorized_folder,
    sanitize_untrusted_text,
    validate_note_title,
)
from aurix.vision.analyzer import _scrub_sensitive_text


def _default_file_opener(path: Path) -> int | None:
    if os.name == "nt" and hasattr(os, "startfile"):
        os.startfile(str(path))  # noqa: S606 - path already validated inside authorized folder
    return None


class DocumentController:
    """Reads, creates, and verifies documents and PowerPoint decks inside authorized folders."""

    def __init__(
        self,
        workspace_dir: Path,
        *,
        allowed_dirs: Iterable[Path] = (),
        file_opener: Callable[[Path], int | None] | None = None,
        window_verifier: Callable[[str, int | None], bool] | None = None,
    ) -> None:
        self.workspace_dir = Path(workspace_dir)
        self.allowed_dirs = tuple(allowed_dirs)
        self._file_opener = file_opener or _default_file_opener
        self._window_verifier = window_verifier

    def _resolve_existing_file(self, path_or_query: str, folder: str) -> Path:
        raw = (path_or_query or "").strip()
        if not raw:
            raise PolicyError("INVALID_ARGUMENT", "Document path or query cannot be empty.")

        folder_root = resolve_authorized_folder(folder, self.workspace_dir, self.allowed_dirs)
        cand = Path(raw).expanduser()
        if cand.is_absolute():
            if _is_reparse_or_symlink(cand):
                raise PolicyError("JUNCTION_ESCAPE", "Document path cannot be a symlink or junction.")
            cand_real = Path(os.path.realpath(cand))
            norm_root = os.path.normcase(str(folder_root))
            norm_cand = os.path.normcase(str(cand_real))
            # Also allow files inside workspace_dir even if `folder` was 'documents'.
            ws_real = Path(os.path.realpath(os.path.abspath(os.fspath(self.workspace_dir))))
            norm_ws = os.path.normcase(str(ws_real))
            in_root = os.path.commonpath([norm_root, norm_cand]) == norm_root
            in_ws = os.path.commonpath([norm_ws, norm_cand]) == norm_ws
            if not (in_root or in_ws):
                raise PolicyError("PATH_TRAVERSAL", "Document resolves outside authorized folders.")
            if not cand_real.is_file():
                raise PolicyError("FILE_NOT_FOUND", f"File '{cand_real}' does not exist.")
            return cand_real

        # Relative filename or search substring inside `folder_root`.
        direct = folder_root / raw
        if direct.exists() and direct.is_file() and not _is_reparse_or_symlink(direct):
            return Path(os.path.realpath(direct))

        needle = raw.lower()
        tokens = [tok for tok in needle.replace("_", " ").replace("-", " ").split() if tok]
        for entry in os.scandir(folder_root):
            ep = Path(entry.path)
            if _is_reparse_or_symlink(ep):
                continue
            if entry.is_file(follow_symlinks=False):
                fname_l = entry.name.lower()
                fname_norm = fname_l.replace("_", " ").replace("-", " ")
                if (needle in fname_l) or (tokens and all(tok in fname_norm for tok in tokens)):
                    return Path(os.path.realpath(ep))

        raise PolicyError("FILE_NOT_FOUND", f"No document matching '{raw}' found in '{folder_root.name}'.")

    def read_document(
        self,
        path_or_query: str,
        folder: str = "documents",
        max_chars: int = 4000,
        *,
        action_id: str,
    ) -> ActionResult:
        """Read text safely from .txt, .md, .csv, .json, .docx, or .pdf in an authorized folder."""
        try:
            target = self._resolve_existing_file(path_or_query, folder)
        except PolicyError as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="read_document",
                status="failed",
                ok=False,
                message=exc.message,
                error_code=exc.error_code,
            )

        ext = target.suffix.lower()
        try:
            if ext in {".txt", ".md", ".csv", ".json", ".log"}:
                raw_text = target.read_text(encoding="utf-8", errors="replace")
            elif ext == ".docx":
                if DocxDocument is None:
                    raise RuntimeError("python-docx is not installed.")
                doc = DocxDocument(str(target))
                raw_text = "\n".join(p.text for p in doc.paragraphs if p.text.strip())
            elif ext == ".pdf":
                if PdfReader is None:
                    raise RuntimeError("pypdf is not installed.")
                reader = PdfReader(str(target))
                pages_txt = [page.extract_text() or "" for page in reader.pages[:20]]
                raw_text = "\n".join(pages_txt)
            else:
                return ActionResult(
                    action_id=action_id,
                    tool_name="read_document",
                    status="failed",
                    ok=False,
                    message=f"Unsupported document format '{ext}' for '{target.name}'.",
                    error_code="UNSUPPORTED_FORMAT",
                )
        except Exception as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="read_document",
                status="failed",
                ok=False,
                message=f"Failed to read '{target.name}': {exc}",
                error_code="READ_FAILED",
            )

        scrubbed = _scrub_sensitive_text(raw_text)
        bounded = sanitize_untrusted_text(scrubbed, max_chars=max(200, min(8000, int(max_chars))))
        return ActionResult(
            action_id=action_id,
            tool_name="read_document",
            status="verified",
            ok=True,
            message=f"Read document '{target.name}' ({len(raw_text)} chars).",
            evidence={"filename": target.name, "char_count": len(raw_text), "text": bounded},
            artifact_paths=[str(target)],
        )

    def _safe_new_target(self, title: str, folder: str, ext: str) -> Path:
        base_txt = validate_note_title(title)
        stem = base_txt[:-4]
        filename = f"{stem}.{ext.lstrip('.')}"
        folder_root = resolve_authorized_folder(folder, self.workspace_dir, self.allowed_dirs)
        candidate = folder_root / filename
        if candidate.exists():
            if _is_reparse_or_symlink(candidate):
                raise PolicyError("JUNCTION_ESCAPE", "Target file cannot be a symlink or junction.")
            raise PolicyError("DUPLICATE_FILE", f"File '{filename}' already exists in '{folder_root.name}'; refusing to overwrite.")
        return candidate

    def create_document(
        self,
        title: str,
        content: str,
        folder: str = "documents",
        format: str = "txt",
        *,
        action_id: str,
    ) -> ActionResult:
        """Create and verify a .txt, .md, or .docx document inside an authorized folder."""
        fmt = (format or "txt").strip().lower()
        if fmt not in {"txt", "md", "docx"}:
            return ActionResult(
                action_id=action_id,
                tool_name="create_document",
                status="failed",
                ok=False,
                message=f"Unsupported document format '{fmt}'. Use txt, md, or docx.",
                error_code="INVALID_ARGUMENT",
            )

        try:
            target = self._safe_new_target(title, folder, fmt)
        except PolicyError as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="create_document",
                status="failed",
                ok=False,
                message=exc.message,
                error_code=exc.error_code,
            )

        try:
            if fmt in {"txt", "md"}:
                with target.open("x", encoding="utf-8", newline="\n") as handle:
                    handle.write(content)
                verified_text = target.read_text(encoding="utf-8")
                if verified_text != content:
                    raise RuntimeError("Disk read-back verification mismatch.")
            else:
                if DocxDocument is None:
                    raise RuntimeError("python-docx is not installed.")
                doc = DocxDocument()
                doc.add_heading(title.strip(), level=1)
                for para in content.split("\n\n"):
                    if para.strip():
                        doc.add_paragraph(para.strip())
                doc.save(str(target))
                check_doc = DocxDocument(str(target))
                if not check_doc.paragraphs:
                    raise RuntimeError("Saved DOCX contains no paragraphs.")
            size_bytes = target.stat().st_size
        except FileExistsError:
            return ActionResult(
                action_id=action_id,
                tool_name="create_document",
                status="failed",
                ok=False,
                message=f"File '{target.name}' already exists; refusing to overwrite.",
                error_code="DUPLICATE_FILE",
            )
        except Exception as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="create_document",
                status="failed",
                ok=False,
                message=f"Failed to create or verify '{target.name}': {exc}",
                error_code="WRITE_FAILED",
            )

        return ActionResult(
            action_id=action_id,
            tool_name="create_document",
            status="verified",
            ok=True,
            message=f"Created and verified '{target.name}' in '{target.parent.name}' ({size_bytes} bytes).",
            evidence={"filename": target.name, "size_bytes": size_bytes, "format": fmt},
            artifact_paths=[str(target)],
        )

    def create_presentation(
        self,
        title: str,
        slides_json: str,
        folder: str = "documents",
        open_after: bool = False,
        *,
        action_id: str,
    ) -> ActionResult:
        """Create a verified .pptx presentation and optionally open it."""
        if Presentation is None:
            return ActionResult(
                action_id=action_id,
                tool_name="create_presentation",
                status="failed",
                ok=False,
                message="python-pptx is not installed.",
                error_code="PPTX_UNAVAILABLE",
            )

        try:
            slides_data = json.loads(slides_json)
            if not isinstance(slides_data, list) or not slides_data:
                raise ValueError("slides_json must be a non-empty JSON list of slide objects.")
        except Exception as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="create_presentation",
                status="failed",
                ok=False,
                message=f"Invalid slides_json: {exc}",
                error_code="INVALID_ARGUMENT",
            )

        try:
            target = self._safe_new_target(title, folder, "pptx")
        except PolicyError as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="create_presentation",
                status="failed",
                ok=False,
                message=exc.message,
                error_code=exc.error_code,
            )

        try:
            prs = Presentation()
            for idx, item in enumerate(slides_data[:20]):
                if not isinstance(item, dict):
                    continue
                s_title = str(item.get("title", f"Slide {idx + 1}")).strip()
                bullets = [str(b).strip() for b in (item.get("bullets") or []) if str(b).strip()]

                layout = prs.slide_layouts[0 if idx == 0 and len(bullets) <= 2 else 1]
                slide = prs.slides.add_slide(layout)
                if slide.shapes.title is not None:
                    slide.shapes.title.text = s_title

                if len(slide.placeholders) > 1:
                    body = slide.placeholders[1]
                    tf = body.text_frame
                    if layout == prs.slide_layouts[0]:
                        tf.text = " — ".join(bullets) if bullets else ""
                    elif bullets:
                        tf.text = bullets[0]
                        for extra in bullets[1:]:
                            p = tf.add_paragraph()
                            p.text = extra
                            p.level = 0

            prs.save(str(target))
            reopened = Presentation(str(target))
            slide_count = len(reopened.slides)
            if slide_count <= 0:
                raise RuntimeError("Generated PPTX has 0 slides.")
            size_bytes = target.stat().st_size
        except Exception as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="create_presentation",
                status="failed",
                ok=False,
                message=f"Failed to create or verify presentation: {exc}",
                error_code="PPTX_FAILED",
            )

        opened = False
        window_verified = False
        if open_after:
            try:
                pid = self._file_opener(target)
                opened = True
                if self._window_verifier is not None:
                    window_verified = bool(self._window_verifier(target.stem, pid))
            except Exception:
                opened = False

        open_note = ""
        if open_after:
            if opened and window_verified:
                open_note = " Opened and verified presentation window."
            elif opened:
                open_note = " Launched default viewer to open the presentation."
            else:
                open_note = " Saved cleanly, though automatic opening did not succeed."

        return ActionResult(
            action_id=action_id,
            tool_name="create_presentation",
            status="verified",
            ok=True,
            message=(
                f"Created and verified presentation '{target.name}' ({slide_count} slides, "
                f"{size_bytes} bytes) in '{target.parent.name}'.{open_note}"
            ),
            evidence={
                "filename": target.name,
                "slide_count": slide_count,
                "size_bytes": size_bytes,
                "opened": opened,
                "window_verified": window_verified,
            },
            artifact_paths=[str(target)],
        )
