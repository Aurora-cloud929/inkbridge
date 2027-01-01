"""
InkBridge — Editable handwriting notebook converter (20-way across 5 formats):
  Huawei Notes (.hinote) <-> GoodNotes 6 (.goodnotes) <-> Notein (.in) <-> StarNote (.note) <-> OneNote (.onenote.zip / .one)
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

__version__ = "0.3.0"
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
    onenote_options: Optional[dict] = None,
) -> dict:
    """Convert any supported notebook (.hinote / .goodnotes / .in / .note / .onenote.zip) to any other format.

    ``starnote_options`` is only used when the target is StarNote; see
    :func:`inkbridge.formats.starnote.write_starnote`.
    ``onenote_options`` is only used when the target is OneNote; see
    :func:`inkbridge.formats.onenote.write_onenote`.
    """
    t0 = time.time()
    in_p = Path(input_path).expanduser().resolve()
    src_fmt = normalize_format(source_format) if source_format else detect_format(in_p)
    dst_fmt = normalize_format(target_format)

    doc = read_document(in_p, fmt=src_fmt, page_filter=pages, include_images=include_images)
    if pages and len(doc.pages) != len(set(pages)):
        raise ValueError("Some requested pages are outside the notebook page range")
    if title:
        doc.title = title

    if output_path is None:
        ext = FORMAT_EXTENSIONS[dst_fmt]
        stem = in_p.name
        for suf in (".onenote.zip", ".hinote.bin", ".hinote", ".goodnotes", ".note", ".in", ".xml"):
            if stem.lower().endswith(suf):
                stem = stem[: -len(suf)]
                break
        out_p = in_p.with_name(f"{stem}{ext}")
    else:
        out_p = Path(output_path).expanduser().resolve()

    stats = write_document(doc, out_p, target_format=dst_fmt, stroke_mode=stroke_mode,
                           image_mode=image_mode, starnote_options=starnote_options,
                           onenote_options=onenote_options, verify_kit=verify)
    if dst_fmt == "onenote":
        ver = stats.pop("package_check")
    else:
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
    if src_fmt == "onenote":
        return dict(verify_document(in_p, fmt=src_fmt), path=str(in_p), note_id=None,
                    pdf_attachments=0, size_mb=round(in_p.stat().st_size / (1024 * 1024), 2))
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
    """Verify structural integrity of a .hinote, .goodnotes, .in, .note, or .onenote.zip file."""
    in_p = Path(input_path).expanduser().resolve()
    return verify_document(in_p, fmt=fmt)
