"""Format registry and auto-detection for InkBridge."""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Optional

from ..ir import NoteDocument
from .goodnotes import read_goodnotes, verify_goodnotes, write_goodnotes
from .hinote import read_hinote, verify_hinote, write_hinote
from .notein import read_notein, verify_notein, write_notein
from .onenote import MANIFEST, NS as ONENOTE_NS, read_onenote, verify_onenote, write_onenote
from .starnote import read_starnote, verify_starnote, write_starnote

FORMAT_EXTENSIONS = {
    "hinote": ".hinote",
    "goodnotes": ".goodnotes",
    "notein": ".in",
    "starnote": ".note",
    "onenote": ".onenote.zip",
}

FORMAT_ALIASES = {
    "hinote": "hinote",
    "huawei": "hinote",
    "hw": "hinote",
    ".hinote": "hinote",
    "goodnotes": "goodnotes",
    "gn": "goodnotes",
    "gn6": "goodnotes",
    ".goodnotes": "goodnotes",
    "notein": "notein",
    "in": "notein",
    ".in": "notein",
    "yibiji": "notein",
    "starnote": "starnote",
    "note": "starnote",
    "boox": "starnote",
    "onyx": "starnote",
    ".note": "starnote",
    "onenote": "onenote",
    "one": "onenote",
    ".onenote.zip": "onenote",
    ".one": "onenote",
}


def normalize_format(fmt: str) -> str:
    key = fmt.strip().lower()
    if key not in FORMAT_ALIASES:
        raise ValueError(
            f"Unsupported format {fmt!r}. Supported: hinote, goodnotes, notein, starnote, onenote")
    return FORMAT_ALIASES[key]


def detect_format(path: Path) -> str:
    """Detect notebook format from extension and ZIP archive contents."""
    low = path.name.lower()
    if low.endswith(".onenote.zip"):
        return "onenote"
    if low.endswith(".hinote") or low.endswith(".hinote.bin"):
        return "hinote"
    if low.endswith(".goodnotes"):
        return "goodnotes"
    if low.endswith(".in"):
        return "notein"
    if low.endswith(".note"):
        return "starnote"
    if low.endswith(".xml") and path.is_file():
        head = path.read_bytes()[:2048]
        if ONENOTE_NS.encode("ascii") in head:
            return "onenote"

    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path, "r") as z:
            names = set(z.namelist())
            if MANIFEST in names:
                return "onenote"
            if "schema.pb" in names and "index.events.pb" in names:
                return "goodnotes"
            if "note_meta.json" in names or any(n.startswith("note_database_") for n in names):
                return "notein"
            if any(n.endswith(".jhinote") for n in names):
                return "hinote"
            if any(n.endswith("/note/pb/note_info") for n in names):
                return "starnote"

    raise ValueError(f"Cannot detect notebook format for: {path}")


def read_document(
    path: Path,
    *,
    fmt: Optional[str] = None,
    page_filter=None,
    include_images: bool = True,
) -> NoteDocument:
    src_fmt = normalize_format(fmt) if fmt else detect_format(path)
    if src_fmt == "hinote":
        return read_hinote(path, page_filter=page_filter, include_images=include_images)
    if src_fmt == "goodnotes":
        return read_goodnotes(path, page_filter=page_filter, include_images=include_images)
    if src_fmt == "notein":
        return read_notein(path, page_filter=page_filter, include_images=include_images)
    if src_fmt == "starnote":
        return read_starnote(path, page_filter=page_filter, include_images=include_images)
    if src_fmt == "onenote":
        return read_onenote(path, page_filter=page_filter, include_images=include_images)
    raise ValueError(f"Unsupported source format: {src_fmt}")


def write_document(
    doc: NoteDocument,
    out_path: Path,
    *,
    target_format: str,
    stroke_mode: str = "vector",
    image_mode: str = "native",
    starnote_options: Optional[dict] = None,
    onenote_options: Optional[dict] = None,
    verify_kit: bool = True,
) -> dict:
    dst_fmt = normalize_format(target_format)
    starnote_options = dict(starnote_options or {})
    onenote_options = dict(onenote_options or {})
    if dst_fmt == "onenote":
        res = write_onenote(doc, out_path, verify=verify_kit, **onenote_options)
    elif dst_fmt == "hinote":
        res = write_hinote(doc, out_path)
    elif dst_fmt == "goodnotes":
        res = write_goodnotes(doc, out_path, stroke_mode=stroke_mode, image_mode=image_mode)
    elif dst_fmt == "notein":
        res = write_notein(doc, out_path)
    elif dst_fmt == "starnote":
        kwargs = dict(starnote_options)
        kwargs.setdefault("title", doc.title or None)
        res = write_starnote(doc, out_path, **kwargs)
    else:
        raise ValueError(f"Unsupported target format: {dst_fmt}")
    if "size_mb" not in res and "output_bytes" in res:
        res["size_mb"] = round(res["output_bytes"] / (1024 * 1024), 2)
    return res


def verify_document(path: Path, *, fmt: Optional[str] = None) -> dict:
    f = normalize_format(fmt) if fmt else detect_format(path)
    if f == "onenote":
        res = verify_onenote(path)
    elif f == "hinote":
        res = verify_hinote(path)
    elif f == "goodnotes":
        res = verify_goodnotes(path)
    elif f == "notein":
        res = verify_notein(path)
    elif f == "starnote":
        res = verify_starnote(path)
    else:
        raise ValueError(f"Unsupported format: {f}")
    if "ok" not in res:
        res = {"ok": bool(res.get("verified", True)), **res}
    return res
