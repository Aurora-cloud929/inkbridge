"""
InkBridge — Editable handwriting notebook converter (12-way across 4 formats):
  Huawei Notes (.hinote) <-> GoodNotes 6 (.goodnotes) <-> Notein (.in) <-> StarNote (.note)
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import List, Optional

from .formats import (
    FORMAT_EXTENSIONS,
    detect_format,
    normalize_format,
    read_document,
    verify_document,
    write_document,
)
from .ir import ImageElement, NoteDocument, NotePage, PdfBackground, Stroke, StrokePoint

__version__ = "0.2.1"
__all__ = [
    "__version__",
    "NoteDocument",
    "NotePage",
    "Stroke",
    "StrokePoint",
    "ImageElement",
    "PdfBackground",
    "convert",
    "inspect_file",
    "verify_file",
    "detect_format",
    "normalize_format",
]


def _automatic_output_path(source: Path, target_format: str, directory: Optional[Path] = None) -> Path:
    """Choose a free name for an implicit output, including earlier items in a batch."""
    stem = source.name
    for suffix in (".hinote.bin", *FORMAT_EXTENSIONS.values()):
        if stem.lower().endswith(suffix):
            stem = stem[:-len(suffix)]
            break

    ext = FORMAT_EXTENSIONS[target_format]
    candidate = (directory or source.parent) / f"{stem}{ext}"
    # Preserve the GUI's existing _converted convention for same-format exports.
    number = 1
    while candidate.exists() or candidate.is_symlink():
        suffix = "_converted" if number == 1 else f"_converted_{number}"
        candidate = candidate.with_name(f"{stem}{suffix}{ext}")
        number += 1
    return candidate


def convert(
    input_path: str | Path,
    target_format: str,
    output_path: Optional[str | Path] = None,
    *,
    source_format: Optional[str] = None,
    title: Optional[str] = None,
    pages: Optional[List[int]] = None,
    stroke_mode: str = "vector",
    image_mode: str = "native",
    include_images: bool = True,
    verify: bool = True,
    starnote_options: Optional[dict] = None,
) -> dict:
    """Convert any supported notebook (.hinote / .goodnotes / .in / .note) to any other format.

    Without ``output_path``, choose a free filename next to the input.
    ``starnote_options`` is only used when the target is StarNote; see
    :func:`inkbridge.formats.starnote.write_starnote`.
    """
    t0 = time.time()
    in_p = Path(input_path).expanduser().resolve()
    src_fmt = normalize_format(source_format) if source_format else detect_format(in_p)
    dst_fmt = normalize_format(target_format)

    doc = read_document(in_p, fmt=src_fmt, page_filter=pages, include_images=include_images)
    if title:
        doc.title = title

    if output_path is None:
        out_p = _automatic_output_path(in_p, dst_fmt)
    else:
        out_p = Path(output_path).expanduser().resolve()

    stats = write_document(doc, out_p, target_format=dst_fmt, stroke_mode=stroke_mode,
                           image_mode=image_mode, starnote_options=starnote_options)
    ver = verify_document(out_p, fmt=dst_fmt) if verify else None
    elapsed = round(time.time() - t0, 3)

    return {
        "ok": True,
        "source_format": src_fmt,
        "target_format": dst_fmt,
        "input_path": str(in_p),
        "output_path": str(out_p),
        "title": doc.title,
        "stats": stats,
        "verify": ver,
        "warnings": doc.warnings,
        "elapsed_s": elapsed,
    }


def inspect_file(input_path: str | Path, *, fmt: Optional[str] = None) -> dict:
    """Inspect metadata, page counts, strokes, images, and PDFs of a notebook file."""
    in_p = Path(input_path).expanduser().resolve()
    src_fmt = normalize_format(fmt) if fmt else detect_format(in_p)
    doc = read_document(in_p, fmt=src_fmt)
    return {
        "ok": True,
        "path": str(in_p),
        "format": src_fmt,
        "title": doc.title,
        "note_id": doc.source_note_id or None,
        "pages": len(doc.pages),
        "pdf_attachments": len(doc.pdf_attachments),
        "pdf_bg_pages": sum(1 for p in doc.pages if p.pdf_bg is not None),
        "bg_image_pages": sum(1 for p in doc.pages if p.bg_image is not None),
        "strokes": sum(len(p.strokes) for p in doc.pages),
        "points": sum(len(s.points) for p in doc.pages for s in p.strokes),
        "images": sum(len(p.images) for p in doc.pages),
        "size_mb": round(in_p.stat().st_size / (1024 * 1024), 2),
        "warnings": doc.warnings,
    }


def verify_file(input_path: str | Path, *, fmt: Optional[str] = None) -> dict:
    """Verify structural integrity of a .hinote, .goodnotes, .in, or .note file."""
    in_p = Path(input_path).expanduser().resolve()
    return verify_document(in_p, fmt=fmt)
