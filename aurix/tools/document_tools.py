"""Safe authorized document reading, creation, and PowerPoint presentation generation."""

from __future__ import annotations

import csv
import json
import math
import os
from pathlib import Path
from typing import Any, Callable, Iterable
import xml.etree.ElementTree as ET
import zipfile

try:
    from PIL import Image, ImageDraw
except ImportError:  # pragma: no cover - optional fallback
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]

try:
    import openpyxl
except ImportError:  # pragma: no cover - stdlib OOXML fallback handles .xlsx cleanly
    openpyxl = None  # type: ignore[assignment]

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

    @staticmethod
    def _load_spreadsheet_rows(target: Path) -> tuple[list[str], list[dict[str, str]]]:
        ext = target.suffix.lower()
        if ext == ".csv":
            with target.open("r", encoding="utf-8", errors="replace", newline="") as fh:
                reader = list(csv.reader(fh))
            if not reader:
                return [], []
            headers = [h.strip() or f"col_{i + 1}" for i, h in enumerate(reader[0])]
            rows: list[dict[str, str]] = []
            for raw in reader[1:]:
                if not any(cell.strip() for cell in raw):
                    continue
                row = {
                    headers[i]: (raw[i].strip() if i < len(raw) else "")
                    for i in range(len(headers))
                }
                rows.append(row)
            return headers, rows

        if ext == ".xlsx":
            if openpyxl is not None:
                wb = openpyxl.load_workbook(str(target), data_only=True, read_only=True)
                try:
                    ws = wb.active
                    raw_rows = list(ws.iter_rows(values_only=True))
                finally:
                    wb.close()
                if not raw_rows:
                    return [], []
                headers = [str(c).strip() if c is not None else f"col_{i + 1}" for i, c in enumerate(raw_rows[0])]
                rows = []
                for raw in raw_rows[1:]:
                    if not any(v is not None and str(v).strip() for v in raw):
                        continue
                    rows.append(
                        {
                            headers[i]: (str(raw[i]).strip() if i < len(raw) and raw[i] is not None else "")
                            for i in range(len(headers))
                        }
                    )
                return headers, rows

            # Offline stdlib OOXML fallback (.xlsx is standard ZIP XML)
            with zipfile.ZipFile(str(target), "r") as zf:
                shared: list[str] = []
                if "xl/sharedStrings.xml" in zf.namelist():
                    ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                    for si in ss_root.iter():
                        if si.tag.endswith("}si") or si.tag == "si":
                            text_parts = [t.text or "" for t in si.iter() if (t.tag.endswith("}t") or t.tag == "t")]
                            shared.append("".join(text_parts))
                sheet_name = next(
                    (n for n in sorted(zf.namelist()) if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")),
                    None,
                )
                if sheet_name is None:
                    return [], []
                sh_root = ET.fromstring(zf.read(sheet_name))
                grid: list[list[str]] = []
                for row_el in sh_root.iter():
                    if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
                        continue
                    cur_row: list[str] = []
                    for c_el in row_el:
                        if not (c_el.tag.endswith("}c") or c_el.tag == "c"):
                            continue
                        ctype = c_el.attrib.get("t", "")
                        val_text = ""
                        for child in c_el:
                            if child.tag.endswith("}v") or child.tag == "v":
                                val_text = child.text or ""
                            elif child.tag.endswith("}is") or child.tag == "is":
                                val_text = "".join(t.text or "" for t in child.iter() if t.tag.endswith("}t") or t.tag == "t")
                        if ctype == "s" and val_text.isdigit():
                            idx = int(val_text)
                            val_text = shared[idx] if 0 <= idx < len(shared) else val_text
                        cur_row.append(val_text.strip())
                    if any(cur_row):
                        grid.append(cur_row)
                if not grid:
                    return [], []
                headers = [h or f"col_{i + 1}" for i, h in enumerate(grid[0])]
                rows = [
                    {headers[i]: (r[i] if i < len(r) else "") for i in range(len(headers))}
                    for r in grid[1:]
                ]
                return headers, rows

        raise PolicyError("UNSUPPORTED_FORMAT", f"Unsupported spreadsheet format '{ext}'. Use .csv or .xlsx.")

    def _render_chart(
        self,
        target: Path,
        series: dict[str, float],
        *,
        chart_type: str,
        title: str,
    ) -> Path | None:
        if Image is None or ImageDraw is None or not series:
            return None
        safe_stem = validate_note_title(f"{target.stem}_chart_{chart_type}")[:-4]
        chart_path = target.parent / f"{safe_stem}.png"
        idx = 1
        while chart_path.exists():
            chart_path = target.parent / f"{safe_stem}_{idx}.png"
            idx += 1

        width, height = 800, 460
        img = Image.new("RGB", (width, height), (255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.text((28, 18), title[:70], fill=(24, 34, 56))

        items = list(series.items())[:12]
        max_val = max(abs(v) for _, v in items) or 1.0
        left, top, right, bottom = 70, 64, width - 40, height - 70
        draw.line([(left, bottom), (right, bottom)], fill=(90, 90, 90), width=2)
        draw.line([(left, top), (left, bottom)], fill=(90, 90, 90), width=2)

        n = len(items)
        if chart_type == "pie":
            total = sum(max(0.0, v) for _, v in items) or 1.0
            cx, cy, r = (left + right) // 2 - 60, (top + bottom) // 2, min(140, (bottom - top) // 2 - 10)
            palette = [(52, 120, 246), (16, 185, 129), (245, 158, 11), (239, 68, 68), (139, 92, 246), (14, 165, 233)]
            start_ang = 0.0
            for i, (lbl, val) in enumerate(items):
                sweep = max(0.0, val) / total * 360.0
                color = palette[i % len(palette)]
                draw.pieslice([cx - r, cy - r, cx + r, cy + r], start=start_ang, end=start_ang + sweep, fill=color)
                ly = top + i * 24
                draw.rectangle([right - 210, ly, right - 196, ly + 14], fill=color)
                draw.text((right - 190, ly), f"{lbl[:16]}: {val:.1f}", fill=(40, 40, 40))
                start_ang += sweep
        elif chart_type == "line":
            pts: list[tuple[int, int]] = []
            span_x = max(1, right - left - 40)
            for i, (lbl, val) in enumerate(items):
                px = left + 20 + int((i / max(1, n - 1)) * span_x)
                py = bottom - int((max(0.0, val) / max_val) * (bottom - top - 20))
                pts.append((px, py))
                draw.text((px - 18, bottom + 10), str(lbl)[:10], fill=(50, 50, 50))
            if len(pts) >= 2:
                draw.line(pts, fill=(37, 99, 235), width=3)
            for px, py in pts:
                draw.ellipse([px - 5, py - 5, px + 5, py + 5], fill=(29, 78, 216))
        else:
            slot_w = max(24, (right - left - 20) // max(1, n))
            bar_w = max(14, int(slot_w * 0.6))
            for i, (lbl, val) in enumerate(items):
                x0 = left + 16 + i * slot_w
                bar_h = int((max(0.0, val) / max_val) * (bottom - top - 20))
                y0 = bottom - bar_h
                draw.rectangle([x0, y0, x0 + bar_w, bottom], fill=(59, 130, 246))
                draw.text((x0, bottom + 8), str(lbl)[:10], fill=(50, 50, 50))

        img.save(str(chart_path), format="PNG")
        return chart_path if chart_path.is_file() else None

    def analyze_spreadsheet(
        self,
        path_or_query: str,
        folder: str = "documents",
        metric_column: str = "",
        group_by: str = "",
        generate_chart: bool = False,
        chart_type: str = "bar",
        *,
        action_id: str,
    ) -> ActionResult:
        """Analyze a .csv or .xlsx spreadsheet in an authorized folder and optionally render a verified chart."""
        ct = (chart_type or "bar").strip().lower()
        if ct not in {"bar", "line", "pie"}:
            return ActionResult(
                action_id=action_id,
                tool_name="analyze_spreadsheet",
                status="failed",
                ok=False,
                message=f"Unsupported chart_type '{chart_type}'. Use bar, line, or pie.",
                error_code="INVALID_ARGUMENT",
            )

        try:
            target = self._resolve_existing_file(path_or_query, folder)
            headers, rows = self._load_spreadsheet_rows(target)
        except PolicyError as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="analyze_spreadsheet",
                status="failed",
                ok=False,
                message=exc.message,
                error_code=exc.error_code,
            )
        except Exception as exc:
            return ActionResult(
                action_id=action_id,
                tool_name="analyze_spreadsheet",
                status="failed",
                ok=False,
                message=f"Failed to read spreadsheet '{path_or_query}': {exc}",
                error_code="SPREADSHEET_ERROR",
            )

        if not headers or not rows:
            return ActionResult(
                action_id=action_id,
                tool_name="analyze_spreadsheet",
                status="failed",
                ok=False,
                message=f"Spreadsheet '{target.name}' contains no data rows.",
                error_code="EMPTY_SPREADSHEET",
            )

        numeric_stats: dict[str, dict[str, float]] = {}
        for col in headers:
            nums: list[float] = []
            for r in rows:
                raw = str(r.get(col, "")).replace(",", "").replace("$", "").strip()
                if not raw:
                    continue
                try:
                    val = float(raw)
                    if not math.isnan(val) and not math.isinf(val):
                        nums.append(val)
                except ValueError:
                    continue
            if nums and len(nums) >= max(1, len(rows) // 2):
                numeric_stats[col] = {
                    "count": float(len(nums)),
                    "sum": round(sum(nums), 3),
                    "avg": round(sum(nums) / len(nums), 3),
                    "min": round(min(nums), 3),
                    "max": round(max(nums), 3),
                }

        chosen_metric = metric_column.strip() if metric_column.strip() in numeric_stats else (
            next(iter(numeric_stats), "")
        )
        chosen_group = group_by.strip() if group_by.strip() in headers else (
            next((h for h in headers if h != chosen_metric), headers[0])
        )

        grouped_totals: dict[str, float] = {}
        if chosen_metric:
            for r in rows:
                gkey = sanitize_untrusted_text(str(r.get(chosen_group, "Unknown")) or "Unknown", max_chars=60)
                raw = str(r.get(chosen_metric, "")).replace(",", "").replace("$", "").strip()
                try:
                    val = float(raw)
                    grouped_totals[gkey] = round(grouped_totals.get(gkey, 0.0) + val, 3)
                except ValueError:
                    continue

        chart_path: Path | None = None
        if generate_chart and grouped_totals:
            chart_path = self._render_chart(
                target,
                grouped_totals,
                chart_type=ct,
                title=f"{target.stem}: {chosen_metric} by {chosen_group}",
            )

        summary_parts = [
            f"Analyzed '{target.name}' ({len(rows)} rows, {len(headers)} columns).",
        ]
        if numeric_stats:
            for col, st in list(numeric_stats.items())[:4]:
                summary_parts.append(f"{col}: sum={st['sum']}, avg={st['avg']}, min={st['min']}, max={st['max']}.")
        if grouped_totals:
            top_items = ", ".join(f"{k}={v}" for k, v in list(grouped_totals.items())[:5])
            summary_parts.append(f"By {chosen_group}: {top_items}.")
        if chart_path is not None:
            summary_parts.append(f"Generated verified {ct} chart at '{chart_path.name}'.")

        summary_text = sanitize_untrusted_text(_scrub_sensitive_text(" ".join(summary_parts)), max_chars=2500)
        artifacts = [str(target)] + ([str(chart_path)] if chart_path is not None else [])
        return ActionResult(
            action_id=action_id,
            tool_name="analyze_spreadsheet",
            status="verified",
            ok=True,
            message=summary_text,
            evidence={
                "filename": target.name,
                "row_count": len(rows),
                "headers": headers,
                "numeric_stats": numeric_stats,
                "metric_column": chosen_metric,
                "group_by": chosen_group,
                "grouped_totals": grouped_totals,
                "chart_type": ct if chart_path else None,
                "chart_path": str(chart_path) if chart_path else None,
                "text": summary_text,
                "summary": summary_text,
            },
            artifact_paths=artifacts,
        )
