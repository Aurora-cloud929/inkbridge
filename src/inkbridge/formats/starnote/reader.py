"""StarNote (``.note``, Onyx Boox ``com.onyx.galaxy.note``) reader.

Decodes native StarNote ``.note`` ZIP archives into InkBridge's unified
:class:`~inkbridge.ir.NoteDocument` IR so StarNote participates as a full
bidirectional peer alongside Huawei Notes, GoodNotes 6, and Notein:

* ``<doc>/note/pb/note_info`` — document title, live page order (``field 20``),
  deleted page IDs (``field 44``), and fallback canvas dimensions (``field 12``).
* ``<doc>/virtual/page/pb/*`` — repeated ``field 1`` page models (skipping
  deleted pages with ``field 5 != 0``), page rectangles (``field 6/7/8``), and
  native ``import_pdf`` backgrounds (``field 9/10/11``) with ``pageReferenceId``
  xref/generation resolution.
* ``<doc>/point/<page>/<page>#<group>#points`` — external big-endian binary
  point containers decoded via :func:`~inkbridge.formats.starnote.proto.parse_point_container`.
* ``<doc>/shape/<page>#<container>#<ms>.zip`` — repeated ``field 1`` shape
  protobuf models (skipping deleted shapes with ``field 15 != 0``), supporting
  affine 3x3 transforms (``field 8``), ink strokes (type 2 and other ink types
  backed by point blocks), and native floating images (type 19, resolving
  ``resource/data/`` via ``field 14`` and ``resource/pb/`` fallback).
"""

from __future__ import annotations

import io
import json
import math
import re
import struct
import zipfile
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Optional, Set, Tuple

from ...ir import ImageElement, NoteDocument, NotePage, PdfBackground, Stroke, StrokePoint
from .assets import parse_resource_records
from .proto import PointBlock, parse_point_container, parse_protobuf
from .util import value

_PDF_REF_RE = re.compile(r"^pdf-(\d+)-(\d+)$")
_IDENTITY_MATRIX = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)
_DEFAULT_PAGE_SIZE = (2100.0, 2970.0)


def _loads_json(raw: object) -> Optional[dict]:
    if not isinstance(raw, (bytes, bytearray)):
        return None
    try:
        parsed = json.loads(raw.decode("utf-8", errors="ignore"))
        return parsed if isinstance(parsed, dict) else None
    except Exception:
        return None


def _parse_rect(obj: Optional[dict]) -> Optional[Tuple[float, float, float, float]]:
    if not isinstance(obj, dict):
        return None
    try:
        left = float(obj.get("left", 0.0))
        top = float(obj.get("top", 0.0))
        right = float(obj.get("right", 0.0))
        bottom = float(obj.get("bottom", 0.0))
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in (left, top, right, bottom)):
        return None
    if right <= left or bottom <= top:
        return None
    return (left, top, right, bottom)


def _parse_matrix(raw: object) -> Tuple[float, ...]:
    obj = _loads_json(raw)
    if not obj or obj.get("isEmpty") is True:
        return _IDENTITY_MATRIX
    vals = obj.get("values")
    if isinstance(vals, list) and len(vals) >= 6:
        try:
            floats = [float(v) for v in vals[:9]]
            while len(floats) < 9:
                floats.append(_IDENTITY_MATRIX[len(floats)])
            if all(math.isfinite(v) for v in floats):
                return tuple(floats)
        except (TypeError, ValueError):
            pass
    return _IDENTITY_MATRIX


def _apply_matrix(mat: Tuple[float, ...], x: float, y: float) -> Tuple[float, float]:
    return (
        mat[0] * x + mat[1] * y + mat[2],
        mat[3] * x + mat[4] * y + mat[5],
    )


def _decode_argb(raw_val: object) -> Tuple[float, float, float, float]:
    if raw_val is None:
        return (0.0, 0.0, 0.0, 1.0)
    argb32 = int(raw_val) & 0xFFFFFFFF
    a = ((argb32 >> 24) & 0xFF) / 255.0
    r = ((argb32 >> 16) & 0xFF) / 255.0
    g = ((argb32 >> 8) & 0xFF) / 255.0
    b = (argb32 & 0xFF) / 255.0
    return (r, g, b, a)


def _decode_float32(raw_val: object, default: float) -> float:
    if isinstance(raw_val, (bytes, bytearray)) and len(raw_val) == 4:
        val = struct.unpack("<f", raw_val)[0]
        if math.isfinite(val):
            return float(val)
    return default


def _resolve_zip_entry(
    entries: Dict[str, bytes],
    doc_id: str,
    raw_path: str,
    subdir: str,
) -> Optional[str]:
    if not raw_path:
        return None
    norm = raw_path.replace("\\", "/").lstrip("/")
    candidates = [norm]
    if norm.startswith("document/"):
        candidates.append(norm[len("document/"):])
    if not norm.startswith(f"{doc_id}/"):
        candidates.append(f"{doc_id}/{norm}")
    basename = PurePosixPath(norm).name
    if basename:
        candidates.append(f"{doc_id}/{subdir}/{basename}")
    for cand in candidates:
        if cand in entries:
            return cand
    if basename:
        suffix = f"/{basename}"
        for name in entries:
            if name.startswith(f"{doc_id}/") and name.endswith(suffix):
                return name
    return None


def _build_resource_index(entries: Dict[str, bytes], doc_id: str) -> Dict[str, Tuple[str, str]]:
    """Map resource uniqueId -> (relativePath, localPath) from ``resource/pb/*``."""
    index: Dict[str, Tuple[str, str]] = {}
    prefix = f"{doc_id}/resource/pb/"
    for name, data in entries.items():
        if not name.startswith(prefix):
            continue
        try:
            records = parse_resource_records(data)
        except Exception:
            continue
        for rec in records:
            rid_b = value(rec, 1)
            if not isinstance(rid_b, (bytes, bytearray)):
                continue
            rid = rid_b.decode("utf-8", errors="ignore")
            rel = (value(rec, 8) or b"").decode("utf-8", errors="ignore")
            loc = (value(rec, 12) or b"").decode("utf-8", errors="ignore")
            if rid:
                index[rid] = (rel, loc)
    return index


def _pdf_xref_map(pdf_bytes: bytes) -> Tuple[int, Dict[Tuple[int, int], int]]:
    """Return ``(page_count, {(xref, gen): page_index})`` for a PDF blob."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes))
    xrefs: Dict[Tuple[int, int], int] = {}
    for idx, page in enumerate(reader.pages):
        ref = getattr(page, "indirect_reference", None)
        if ref is not None:
            xrefs[(int(ref.idnum), int(ref.generation))] = idx
    return len(reader.pages), xrefs


def _is_active_shape_zip(name: str, doc_id: str) -> bool:
    if not name.endswith(".zip"):
        return False
    return name.startswith(f"{doc_id}/shape/") or name.startswith(
        f"{doc_id}/document/{doc_id}/shape/"
    )


def _is_cover_template(entries: Dict[str, bytes], doc_id: str, page_id: str) -> bool:
    """Detect StarNote's built-in notebook cover template (e.g. ``cover_*.svg``)."""
    for cand in (
        f"{doc_id}/template/json/{page_id}.template_json",
        f"{doc_id}/document/{doc_id}/template/json/{page_id}.template_json",
    ):
        raw = entries.get(cand)
        if not raw:
            continue
        obj = _loads_json(raw)
        if not obj:
            continue
        img_attr = (obj.get("properties") or {}).get("imageAttr")
        if isinstance(img_attr, dict):
            rel = str(img_attr.get("relativePath") or "").lower()
            if "cover" in PurePosixPath(rel).name or "/cover" in rel:
                return True
    return False


def _extract_template_bg_rgb(
    entries: Dict[str, bytes],
    doc_id: str,
    page_id: str,
) -> Tuple[float, float, float]:
    for cand in (
        f"{doc_id}/template/json/{page_id}.template_json",
        f"{doc_id}/document/{doc_id}/template/json/{page_id}.template_json",
    ):
        raw = entries.get(cand)
        if not raw:
            continue
        obj = _loads_json(raw)
        if not obj:
            continue
        fill = (obj.get("properties") or {}).get("fillAttr")
        if isinstance(fill, dict) and fill.get("enableColor"):
            color = fill.get("color")
            if isinstance(color, int) and not isinstance(color, bool):
                r, g, b, a = _decode_argb(color)
                if a > 0.0:
                    return (r, g, b)
    return (1.0, 1.0, 1.0)


def _decode_f4_pressure(f4: int, max_pressure: float = 32767.0) -> Optional[float]:
    """Decode StarNote's packed ``>bbH`` point f4 field: (int8 tilt_x, int8 tilt_y, uint16 pressure)."""
    p_raw = int(f4) & 0x7FFF
    if p_raw <= 0 or not math.isfinite(max_pressure) or max_pressure <= 0:
        return None
    return max(0.05, min(1.0, p_raw / max_pressure))


def _infer_pen_type(
    rgba: Tuple[float, float, float, float],
    brush_json: Optional[dict],
    kind: object = None,
    pressures: Optional[List[float]] = None,
) -> str:
    if rgba[3] < 0.85:
        return "highlighter"
    if isinstance(brush_json, dict):
        alpha_factor = brush_json.get("alphaFactor")
        if isinstance(alpha_factor, (int, float)) and alpha_factor < 0.85:
            return "highlighter"
    if kind == 5:
        return "fountain"
    if kind == 2:
        return "ballpoint"
    if pressures and (max(pressures) - min(pressures)) > 0.08:
        return "fountain"
    return "ballpoint"


def read_starnote(
    path: Path,
    *,
    page_filter: Optional[Iterable[int]] = None,
    include_images: bool = True,
) -> NoteDocument:
    """Read a StarNote ``.note`` archive into InkBridge's unified :class:`NoteDocument`.

    Supports both InkBridge-generated ``.note`` files and native exports from
    StarNote / Onyx Boox, filtering deleted pages (``field 5 != 0`` or listed in
    ``note_info`` ``field 44``) and deleted shapes (``field 15 != 0``).
    """
    path = Path(path)
    filter_set: Optional[Set[int]] = set(page_filter) if page_filter is not None else None
    warnings: List[str] = []

    with zipfile.ZipFile(path, "r") as z:
        entries: Dict[str, bytes] = {
            info.filename: z.read(info) for info in z.infolist() if not info.is_dir()
        }

    note_info_path = next((n for n in entries if n.endswith("/note/pb/note_info")), None)
    if note_info_path is None:
        raise ValueError(f"Not a valid StarNote archive (missing note/pb/note_info): {path}")
    doc_id = note_info_path.split("/")[0]

    # 1. Decode note_info (repeated field 1; select node matching root doc_id).
    main_node = None
    first_node = None
    for f in parse_protobuf(entries[note_info_path]):
        if f.number != 1 or f.wire_type != 2:
            continue
        candidate = parse_protobuf(f.value)
        if first_node is None:
            first_node = candidate
        if value(candidate, 1) == doc_id.encode("utf-8"):
            main_node = candidate
            break
    if main_node is None:
        main_node = first_node
    if main_node is None:
        raise ValueError(f"StarNote note_info contains no document node: {path}")

    raw_title = value(main_node, 6)
    title = (
        raw_title.decode("utf-8", errors="ignore").strip()
        if isinstance(raw_title, (bytes, bytearray))
        else ""
    ) or path.stem

    page_order_json = _loads_json(value(main_node, 20)) or {}
    listed_pages: List[str] = [
        str(pid) for pid in (page_order_json.get("pageNameList") or []) if pid
    ]
    listed_pos: Dict[str, int] = {pid: idx for idx, pid in enumerate(listed_pages)}

    deleted_json = _loads_json(value(main_node, 44)) or {}
    deleted_page_ids: Set[str] = {
        str(pid) for pid in (deleted_json.get("pageNameList") or []) if pid
    }

    canvas_meta = _loads_json(value(main_node, 12)) or {}
    page_info_map: Dict[str, dict] = (
        canvas_meta.get("pageInfoMap")
        if isinstance(canvas_meta.get("pageInfoMap"), dict)
        else {}
    )
    default_rect = _parse_rect(canvas_meta.get("defaultPageRect"))

    # 2. Decode virtual/page/pb/* (repeated field 1 = one model per page).
    page_records: List[dict] = []
    seen_page_ids: Set[str] = set()
    page_pb_prefix = f"{doc_id}/virtual/page/pb/"
    for name in sorted(k for k in entries if k.startswith(page_pb_prefix)):
        for f in parse_protobuf(entries[name]):
            if f.number != 1 or f.wire_type != 2:
                continue
            model = parse_protobuf(f.value)
            pid_b = value(model, 1)
            if not isinstance(pid_b, (bytes, bytearray)):
                continue
            page_id = pid_b.decode("utf-8", errors="ignore")
            if not page_id or page_id in seen_page_ids:
                continue
            if value(model, 5, 0) or page_id in deleted_page_ids:
                continue
            seen_page_ids.add(page_id)

            order_val = _decode_float32(value(model, 4), float(len(page_records) + 1))
            rect_tuple = (
                _parse_rect(_loads_json(value(model, 6)))
                or _parse_rect(_loads_json(value(model, 7)))
                or _parse_rect(_loads_json(value(model, 8)))
            )
            if rect_tuple is None:
                pinfo = page_info_map.get(page_id) or {}
                rect_tuple = _parse_rect(pinfo.get("pageRectFWithMargin"))
                if rect_tuple is None:
                    pw = pinfo.get("width")
                    ph = pinfo.get("height")
                    if (
                        isinstance(pw, (int, float))
                        and isinstance(ph, (int, float))
                        and math.isfinite(pw)
                        and math.isfinite(ph)
                        and pw > 0
                        and ph > 0
                    ):
                        rect_tuple = (0.0, 0.0, float(pw), float(ph))
            if rect_tuple is None:
                rect_tuple = default_rect or (0.0, 0.0, _DEFAULT_PAGE_SIZE[0], _DEFAULT_PAGE_SIZE[1])

            content_type = (value(model, 9) or b"").decode("utf-8", errors="ignore")
            content_path = (value(model, 10) or b"").decode("utf-8", errors="ignore")
            content_meta = _loads_json(value(model, 11))

            sort_key = (
                (0, float(listed_pos[page_id]))
                if page_id in listed_pos
                else (1, order_val)
            )
            page_records.append(
                {
                    "page_id": page_id,
                    "sort_key": sort_key,
                    "rect": rect_tuple,
                    "content_type": content_type,
                    "content_path": content_path,
                    "content_meta": content_meta,
                }
            )

    page_records.sort(key=lambda r: r["sort_key"])
    if not page_records:
        raise ValueError(f"StarNote archive contains no live pages: {path}")

    # 3. Parse all external point containers (<doc>/point/<page>/<page>#<group>#points).
    blocks_by_key: Dict[Tuple[str, str, str], PointBlock] = {}
    blocks_by_uuid: Dict[str, PointBlock] = {}
    doc_prefix = f"{doc_id}/"
    for name in sorted(entries):
        if not (name.startswith(doc_prefix) and name.endswith("#points")):
            continue
        try:
            container = parse_point_container(entries[name])
        except Exception as exc:
            warnings.append(f"Skipped unreadable StarNote point container {name}: {exc}")
            continue
        parts = PurePosixPath(name).name.split("#")
        p_id = parts[0] if len(parts) >= 3 else ""
        g_id = parts[1] if len(parts) >= 3 else ""
        for blk in container.blocks:
            if p_id and g_id:
                blocks_by_key[(p_id, g_id, blk.uuid)] = blk
            blocks_by_uuid[blk.uuid] = blk

    # 4. Index resource/pb/* metadata for image fallback lookup.
    resource_index = _build_resource_index(entries, doc_id) if include_images else {}

    # 5. Parse all shape archives (<doc>/shape/<page>#<container>#<ms>.zip).
    page_strokes: Dict[str, List[Tuple[int, int, Stroke]]] = {}
    page_images: Dict[str, List[Tuple[int, int, ImageElement]]] = {}
    rect_by_page: Dict[str, Tuple[float, float, float, float]] = {
        rec["page_id"]: rec["rect"] for rec in page_records
    }
    live_page_ids = set(rect_by_page.keys())

    shape_seq = 0
    for name in sorted(entries):
        if not _is_active_shape_zip(name, doc_id):
            continue
        file_page_id = PurePosixPath(name).name.split("#")[0]
        if file_page_id not in live_page_ids:
            continue
        rect_left, rect_top, _, _ = rect_by_page[file_page_id]

        try:
            with zipfile.ZipFile(io.BytesIO(entries[name]), "r") as sz:
                members = [sz.read(m) for m in sz.namelist()]
        except zipfile.BadZipFile as exc:
            warnings.append(f"Skipped unreadable StarNote shape ZIP {name}: {exc}")
            continue

        for raw_member in members:
            for outer_f in parse_protobuf(raw_member):
                if outer_f.number != 1 or outer_f.wire_type != 2:
                    continue
                model = parse_protobuf(outer_f.value)
                # Skip deleted models (field 15 != 0).
                if value(model, 15, 0):
                    continue

                shape_seq += 1
                model_id = (value(model, 1) or b"").decode("utf-8", errors="ignore")
                created_ms = int(value(model, 2, 0) or 0)
                layer = int(value(model, 6, 0) or 0)
                kind = value(model, 12)
                group_id = (value(model, 16) or b"").decode("utf-8", errors="ignore")
                mat = _parse_matrix(value(model, 8))

                block = blocks_by_key.get((file_page_id, group_id, model_id))
                if block is None and model_id:
                    block = blocks_by_uuid.get(model_id)

                # Native image object (shape type 19).
                if kind == 19:
                    if not include_images:
                        continue
                    meta14 = _loads_json(value(model, 14)) or {}
                    img_entry: Optional[str] = None
                    for key in ("relativePath", "localPath"):
                        raw_p = meta14.get(key)
                        if isinstance(raw_p, str) and raw_p:
                            img_entry = _resolve_zip_entry(entries, doc_id, raw_p, "resource/data")
                            if img_entry:
                                break
                    if img_entry is None:
                        uid = meta14.get("uniqueId")
                        if isinstance(uid, str) and uid in resource_index:
                            for raw_p in resource_index[uid]:
                                img_entry = _resolve_zip_entry(entries, doc_id, raw_p, "resource/data")
                                if img_entry:
                                    break
                    if img_entry is None:
                        warnings.append(
                            f"Missing image resource for StarNote image shape {model_id} on page {file_page_id}"
                        )
                        continue

                    img_bytes = entries[img_entry]
                    img_name = PurePosixPath(img_entry).name

                    if block is not None and len(block.points) >= 2:
                        xs = [pt.x for pt in block.points]
                        ys = [pt.y for pt in block.points]
                        x0, x1 = min(xs), max(xs)
                        y0, y1 = min(ys), max(ys)
                        w0, h0 = x1 - x0, y1 - y0
                        cx0, cy0 = (x0 + x1) / 2.0, (y0 + y1) / 2.0
                        cx, cy = _apply_matrix(mat, cx0, cy0)
                        sx = math.hypot(mat[0], mat[3])
                        sy = math.hypot(mat[1], mat[4])
                        w = w0 * sx
                        h = h0 * sy
                        angle_rad = math.atan2(mat[3], mat[0])
                        if abs(angle_rad) < 1e-9:
                            angle_rad = 0.0
                        x = cx - w / 2.0
                        y = cy - h / 2.0
                    else:
                        bbox = _parse_rect(_loads_json(value(model, 7)))
                        if bbox is None:
                            continue
                        x, y = bbox[0], bbox[1]
                        w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
                        angle_rad = 0.0

                    if w <= 0 or h <= 0:
                        continue

                    img_el = ImageElement(
                        filename=img_name,
                        data=img_bytes,
                        x=x - rect_left,
                        y=y - rect_top,
                        w=w,
                        h=h,
                        angle_rad=angle_rad,
                        z_order=len(page_images.get(file_page_id, ())),
                    )
                    page_images.setdefault(file_page_id, []).append((layer, shape_seq, img_el))
                    continue

                # Ink stroke (type 2, or other vector pen types backed by a point block).
                if block is None or not block.points:
                    continue

                rgba = _decode_argb(value(model, 4))
                raw_width = _decode_float32(value(model, 5), 3.0)
                sx = math.hypot(mat[0], mat[3])
                sy = math.hypot(mat[1], mat[4])
                scale_avg = (sx + sy) / 2.0 if (sx > 0 and sy > 0) else 1.0
                width = raw_width * scale_avg
                if not math.isfinite(width) or width <= 0:
                    width = 3.0

                brush_json = _loads_json(value(model, 11))
                max_pressure = 32767.0
                if isinstance(brush_json, dict):
                    mp = brush_json.get("maxPressure")
                    if isinstance(mp, (int, float)) and math.isfinite(mp) and mp > 0:
                        max_pressure = float(mp)

                pts: List[StrokePoint] = []
                decoded_ps: List[float] = []
                for pt in block.points:
                    tx, ty = _apply_matrix(mat, pt.x, pt.y)
                    if math.isfinite(tx) and math.isfinite(ty):
                        pr = _decode_f4_pressure(pt.f4, max_pressure)
                        if pr is not None:
                            decoded_ps.append(pr)
                        pts.append(
                            StrokePoint(
                                x=tx - rect_left,
                                y=ty - rect_top,
                                pressure=pr if pr is not None else 0.75,
                            )
                        )
                if not pts:
                    continue

                pen_type = _infer_pen_type(rgba, brush_json, kind=kind, pressures=decoded_ps)

                stroke = Stroke(
                    points=pts,
                    width=width,
                    rgba=rgba,
                    pen_type=pen_type,
                    created_ms=created_ms,
                )
                page_strokes.setdefault(file_page_id, []).append((layer, shape_seq, stroke))

    # 6. Filter out empty StarNote built-in cover pages when real content pages exist.
    filtered_records: List[dict] = []
    for rec in page_records:
        pid = rec["page_id"]
        has_pdf = rec["content_type"] == "import_pdf" or rec["content_path"].lower().endswith(".pdf")
        has_content = bool(page_strokes.get(pid) or page_images.get(pid) or has_pdf)
        if not has_content and _is_cover_template(entries, doc_id, pid):
            continue
        filtered_records.append(rec)
    if filtered_records:
        page_records = filtered_records

    # 7. Assemble NotePages and PDF attachments.
    pdf_attachments: Dict[str, bytes] = {}
    pdf_id_by_entry: Dict[str, str] = {}
    pdf_info_cache: Dict[str, Tuple[int, Dict[Tuple[int, int], int]]] = {}

    pages: List[NotePage] = []
    for idx, rec in enumerate(page_records, 1):
        if filter_set is not None and idx not in filter_set:
            continue
        page_id = rec["page_id"]
        left, top, right, bottom = rec["rect"]
        width = right - left
        height = bottom - top

        pdf_bg: Optional[PdfBackground] = None
        if rec["content_type"] == "import_pdf" or rec["content_path"].lower().endswith(".pdf"):
            pdf_entry = _resolve_zip_entry(entries, doc_id, rec["content_path"], "resource/content")
            if pdf_entry is not None:
                pdf_id = pdf_id_by_entry.get(pdf_entry)
                if pdf_id is None:
                    base = PurePosixPath(pdf_entry).stem or f"pdf-{len(pdf_attachments) + 1}"
                    pdf_id = base
                    suffix_n = 2
                    while pdf_id in pdf_attachments:
                        pdf_id = f"{base}-{suffix_n}"
                        suffix_n += 1
                    pdf_id_by_entry[pdf_entry] = pdf_id
                    pdf_bytes = entries[pdf_entry]
                    pdf_attachments[pdf_id] = pdf_bytes
                    try:
                        pdf_info_cache[pdf_id] = _pdf_xref_map(pdf_bytes)
                    except Exception as exc:
                        warnings.append(f"Could not inspect PDF background {pdf_entry}: {exc}")
                        pdf_info_cache[pdf_id] = (1, {})

                num_pdf_pages, xref_map = pdf_info_cache[pdf_id]
                meta11 = rec["content_meta"] or {}
                page_index: Optional[int] = None

                # Prefer canonical pageReferenceId ("pdf-<xref>-<gen>") when present.
                ref_id = meta11.get("pageReferenceId")
                if isinstance(ref_id, str):
                    m = _PDF_REF_RE.match(ref_id.strip())
                    if m:
                        ref_key = (int(m.group(1)), int(m.group(2)))
                        if ref_key in xref_map:
                            page_index = xref_map[ref_key]

                if page_index is None:
                    raw_idx = meta11.get("pageIndex")
                    if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) and 0 <= raw_idx < max(1, num_pdf_pages):
                        page_index = raw_idx
                if page_index is None:
                    page_index = 0

                pdf_bg = PdfBackground(pdf_id=pdf_id, page_index=page_index)
            else:
                warnings.append(
                    f"Missing PDF background entry {rec['content_path']!r} on page {idx}"
                )

        ordered_imgs = [
            img for _, _, img in sorted(page_images.get(page_id, ()), key=lambda t: (t[0], t[1]))
        ]
        for z_idx, img in enumerate(ordered_imgs):
            img.z_order = z_idx

        ordered_strokes = [
            st for _, _, st in sorted(page_strokes.get(page_id, ()), key=lambda t: (t[0], t[1]))
        ]

        bg_rgb = _extract_template_bg_rgb(entries, doc_id, page_id)

        pages.append(
            NotePage(
                page_number=idx,
                width=width,
                height=height,
                bg_rgb=bg_rgb,
                strokes=ordered_strokes,
                images=ordered_imgs,
                pdf_bg=pdf_bg,
            )
        )

    return NoteDocument(
        title=title,
        pages=pages,
        pdf_attachments=pdf_attachments,
        source_format="starnote",
        source_note_id=doc_id,
        warnings=warnings,
    )
