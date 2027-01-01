"""
Huawei Notes (.hinote) Reader, Writer, and Verifier.

Supports:
  - Pressure-sensitive vector strokes (big-endian PENCILENGINE .bin, BGR color channel order)
  - Partial stroke erasure clipping (t_start / t_end) and straightened lines (pt_type=2)
  - Native editable floating images (pageElement elementType=1 with angle & z-order)
  - Lossless vector PDF page backgrounds (attachType=3, bkgAttachmentId, bkgAttachmentIndex)
"""

from __future__ import annotations

import gzip
import hashlib
import json
import math
import struct
import time
import uuid as uuidlib
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..ir import ImageElement, NoteDocument, NotePage, PdfBackground, Stroke, StrokePoint
from ..pdf_utils import TINY_WHITE_JPG, detect_image_ext, impose_pdf_pages


def _argb_int_to_rgb(val: int) -> Tuple[float, float, float]:
    u = val & 0xFFFFFFFF
    return (((u >> 16) & 0xFF) / 255.0, ((u >> 8) & 0xFF) / 255.0, (u & 0xFF) / 255.0)


def _rgb_to_argb_int(rgb: Tuple[float, float, float]) -> int:
    r = max(0, min(255, round(rgb[0] * 255)))
    g = max(0, min(255, round(rgb[1] * 255)))
    b = max(0, min(255, round(rgb[2] * 255)))
    u = (0xFF << 24) | (r << 16) | (g << 8) | b
    return u - 0x100000000 if u >= 0x80000000 else u


def _read_jhinote(z: zipfile.ZipFile, name: str) -> dict:
    raw = z.read(name)
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return json.loads(raw.decode("utf-8"))


def _clip_stroke_points(
    raw_pts: List[Tuple[float, float, float, float]],
    t_start: float,
    t_end: float,
) -> List[StrokePoint]:
    if not raw_pts:
        return []
    first_t = raw_pts[0][3]
    last_t = raw_pts[-1][3]
    if t_start <= first_t + 1e-4 and (t_end <= 0.0 or t_end >= last_t - 1e-4):
        return [StrokePoint(p[0], p[1], p[2]) for p in raw_pts]

    lo = max(first_t, t_start)
    hi = min(last_t, t_end) if t_end > 0.0 else last_t
    if hi < lo:
        return []

    out: List[StrokePoint] = []

    def interp(a, b, t) -> StrokePoint:
        dt = b[3] - a[3]
        if abs(dt) < 1e-6:
            return StrokePoint(a[0], a[1], a[2])
        u = max(0.0, min(1.0, (t - a[3]) / dt))
        return StrokePoint(
            a[0] + (b[0] - a[0]) * u,
            a[1] + (b[1] - a[1]) * u,
            a[2] + (b[2] - a[2]) * u,
        )

    for i, pt in enumerate(raw_pts):
        t = pt[3]
        if i > 0:
            prev = raw_pts[i - 1]
            if prev[3] < lo < t:
                out.append(interp(prev, pt, lo))
        if lo - 1e-4 <= t <= hi + 1e-4:
            out.append(StrokePoint(pt[0], pt[1], pt[2]))
        if i > 0:
            prev = raw_pts[i - 1]
            if prev[3] < hi < t:
                out.append(interp(prev, pt, hi))
                break
    return out


def parse_pencilengine_bin(data: bytes, width_factor: float = 0.72) -> List[Stroke]:
    if len(data) < 16 or data[:12] != b"PENCILENGINE":
        raise ValueError("Not a valid PENCILENGINE stroke file")

    hdr_len = struct.unpack(">I", data[12:16])[0]
    pos = hdr_len
    if pos + 48 > len(data):
        return []

    c_hdr, _c_type, _c_ver, c_len = struct.unpack(">IIII", data[pos : pos + 16])
    meta_len = struct.unpack(">I", data[pos + 32 : pos + 36])[0]
    p = pos + c_hdr + meta_len
    end = min(len(data), pos + c_hdr + c_len)

    strokes: List[Stroke] = []
    while p + 16 <= end:
        shdr, stype, _sver, slen = struct.unpack(">IIII", data[p : p + 16])
        nxt = p + shdr + slen
        if nxt > len(data) or shdr < 16:
            break

        if stype == 0 and shdr >= 48:
            m_len, _b_len, pts_off, pts_len = struct.unpack(">IIII", data[p + 32 : p + 48])
            mp = p + shdr
            bp = mp + m_len
            pp = mp + pts_off

            if bp + 32 <= nxt and pp + 20 <= nxt:
                created_ms = struct.unpack(">Q", data[mp : mp + 8])[0]
                t_start, t_end = struct.unpack(">ff", data[mp + 8 : mp + 16])
                flags = struct.unpack(">I", data[mp + 16 : mp + 20])[0]
                if flags == 0:
                    p = nxt
                    continue

                brush_id = struct.unpack(">I", data[bp : bp + 4])[0]
                # Huawei PENCILENGINE stores color floats in B, G, R, A order!
                b_col, g_col, r_col, a_col, opacity, brush_w = struct.unpack(
                    ">6f", data[bp + 8 : bp + 32]
                )
                alpha = max(0.0, min(1.0, a_col * opacity))
                rgba = (
                    max(0.0, min(1.0, r_col)),
                    max(0.0, min(1.0, g_col)),
                    max(0.0, min(1.0, b_col)),
                    alpha,
                )
                pen_type = "highlighter" if alpha < 0.75 else ("ballpoint" if brush_id == 0 else "fountain")

                npts, stride = struct.unpack(">II", data[pp + 4 : pp + 12])
                if stride < 36:
                    stride = 36
                avail = (pts_len - 20) // stride
                npts = min(npts, avail)

                raw_pts: List[Tuple[float, float, float, float]] = []
                q = pp + 20
                for _ in range(npts):
                    x, y = struct.unpack(">ff", data[q : q + 8])
                    pressure = struct.unpack(">f", data[q + 12 : q + 16])[0]
                    pt_idx = struct.unpack(">f", data[q + 32 : q + 36])[0]
                    if math.isfinite(x) and math.isfinite(y):
                        pr = pressure if (math.isfinite(pressure) and 0.0 < pressure <= 2.0) else 0.75
                        raw_pts.append((x, y, pr, pt_idx))
                    q += stride

                clipped = _clip_stroke_points(raw_pts, t_start, t_end)
                if clipped:
                    dedup: List[StrokePoint] = [clipped[0]]
                    for pt in clipped[1:]:
                        if math.hypot(pt.x - dedup[-1].x, pt.y - dedup[-1].y) >= 0.02:
                            dedup.append(pt)
                    if len(dedup) == 1:
                        p0 = dedup[0]
                        dedup.append(StrokePoint(p0.x + 0.1, p0.y + 0.1, p0.pressure))

                    strokes.append(
                        Stroke(
                            points=dedup,
                            width=max(0.3, brush_w * width_factor),
                            rgba=rgba,
                            pen_type=pen_type,
                            created_ms=created_ms,
                        )
                    )
        p = nxt
    return strokes


def encode_pencilengine_bin(
    strokes: List[Stroke],
    scale_x: float = 1.0,
    scale_y: float = 1.0,
    width_scale: float = 1.0 / 0.72,
) -> bytes:
    """Encode IR strokes into big-endian Huawei PENCILENGINE .bin format."""
    stroke_chunks = bytearray()
    valid_count = 0
    now_ms = int(time.time() * 1000)

    for idx_s, st in enumerate(strokes):
        if not st.points:
            continue
        pts = list(st.points)
        if len(pts) == 1:
            p0 = pts[0]
            pts.append(StrokePoint(p0.x + 0.1, p0.y + 0.1, p0.pressure))
        npts = len(pts)
        created = st.created_ms or (now_ms + idx_s)

        # Meta block (68 bytes)
        meta = bytearray(68)
        struct.pack_into(">QffIIQQ", meta, 0, created, 0.0, float(npts - 1), 0x01000000, 0xFFFFFFFF, created, created + npts * 4)

        # Brush block (48 bytes) — B, G, R, A order!
        # Device-verified Huawei Notes brush_id: 1 = fountain (pressure taper), 0 = ballpoint, 2 = gel/highlighter
        r, g, b, a = st.rgba
        if st.pen_type == "ballpoint":
            brush_id = 0
        elif st.pen_type == "highlighter":
            brush_id = 2
        else:
            brush_id = 1
        brush_w = max(0.5, st.width * scale_x * width_scale)
        opacity = a if st.pen_type == "highlighter" else 1.0
        a_col = 1.0 if st.pen_type == "highlighter" else a
        brush = bytearray(48)
        struct.pack_into(">II6f", brush, 0, brush_id, 0, b, g, r, a_col, opacity, brush_w)

        # Points header (20 bytes) + 36B per point
        pts_hdr = struct.pack(">5I", 0, npts, 36, 0, 0)
        pts_body = bytearray(36 * npts)
        for i, pt in enumerate(pts):
            act = 4 if i == 0 else (5 if i == npts - 1 else 6)
            pr = max(0.05, min(1.0, float(pt.pressure)))
            struct.pack_into(
                ">7fIf",
                pts_body,
                i * 36,
                float(pt.x * scale_x),
                float(pt.y * scale_y),
                0.0,
                pr,
                0.0,
                0.0,
                0.2,
                act,
                float(i),
            )

        pts_off = 68 + 48
        pts_len = 20 + len(pts_body)
        slen = pts_off + pts_len
        suuid = uuidlib.uuid4().bytes
        shdr = struct.pack(">4I", 48, 0, 0x00010000, slen) + suuid + struct.pack(">4I", 68, 48, pts_off, pts_len)

        stroke_chunks.extend(shdr)
        stroke_chunks.extend(meta)
        stroke_chunks.extend(brush)
        stroke_chunks.extend(pts_hdr)
        stroke_chunks.extend(pts_body)
        valid_count += 1

    # EOF chunk (40 bytes)
    eof_chunk = struct.pack(">4I", 40, 3, 0x00010000, 0) + uuidlib.uuid4().bytes + struct.pack(">2I", 0, 0)

    # Container chunk (48 bytes header + 12 bytes meta + stroke_chunks + eof)
    c_meta = struct.pack(">3I", 0, 1000, 1000)
    c_len = len(c_meta) + len(stroke_chunks) + len(eof_chunk)
    c_hdr = (
        struct.pack(">4I", 48, 2, 0x00010000, c_len)
        + uuidlib.uuid4().bytes
        + struct.pack(">4I", len(c_meta), valid_count, len(stroke_chunks), 1)
    )

    # File header (76 bytes)
    file_hdr = bytearray(76)
    file_hdr[0:12] = b"PENCILENGINE"
    struct.pack_into(">4I", file_hdr, 12, 76, 0x00010001, 0, 1)

    return bytes(file_hdr) + c_hdr + c_meta + bytes(stroke_chunks) + eof_chunk


def read_hinote(
    path: Path,
    *,
    width_factor: float = 0.72,
    page_filter: Optional[List[int]] = None,
    include_images: bool = True,
) -> NoteDocument:
    """Read a Huawei Notes (.hinote / .hinote.bin) archive into the unified IR."""
    warnings: List[str] = []
    with zipfile.ZipFile(path, "r") as z:
        names = set(z.namelist())
        root_jhinotes = [
            n for n in names if "/" not in n and n.endswith(".jhinote") and n != "custom_md.jhinote"
        ]
        title = path.stem
        note_id = ""
        default_bg = (1.0, 0.9804, 0.9176)
        pdf_attachments: Dict[str, bytes] = {}
        bg_image_attachments: Dict[str, Tuple[str, bytes]] = {}

        if root_jhinotes:
            root = _read_jhinote(z, root_jhinotes[0]).get("customNoteContent", {})
            if isinstance(root, str):
                root = json.loads(root)
            title = root.get("noteTitle") or title
            note_id = str(root.get("id") or "")
            if "pageColor" in root:
                default_bg = _argb_int_to_rgb(int(root["pageColor"]))
            for att in root.get("attachment") or []:
                if att.get("isDelete") or att.get("attachType") != 3:
                    continue
                att_id = att.get("id") or ""
                fname = (att.get("filePath") or "").split("/")[-1]
                zpath = f"files/{fname}"
                if att_id and zpath in names:
                    raw_att = z.read(zpath)
                    if raw_att.startswith(b"%PDF-"):
                        pdf_attachments[att_id] = raw_att
                    elif raw_att.startswith((b"\xff\xd8", b"\x89PNG\r\n\x1a\n")):
                        bg_image_attachments[att_id] = (fname, raw_att)

        page_files = [n for n in names if n.startswith("pages/") and n.endswith(".jhinote")]
        raw_pages = []
        for pf in page_files:
            obj = _read_jhinote(z, pf).get("customNotePageContent", {})
            if isinstance(obj, str):
                obj = json.loads(obj)
            if obj.get("isDelete"):
                continue
            raw_pages.append(obj)

        raw_pages.sort(key=lambda o: (o.get("pageNumber", 0), o.get("createTime", 0)))

        pages: List[NotePage] = []
        unknown_elems: Dict[str, int] = {}
        for idx, obj in enumerate(raw_pages, start=1):
            pnum = int(obj.get("pageNumber") or idx)
            if page_filter is not None and pnum not in page_filter:
                continue

            ratio = float(obj.get("pageRatio") or 0.70695555)
            orient = int(obj.get("pageOrientation", 1))
            if orient == 1:
                hw_w = 1000.0
                hw_h = 1000.0 * ratio
            else:
                hw_w = 1000.0
                hw_h = (1000.0 / ratio) if (0.1 < ratio < 1.0) else (1000.0 * ratio)

            bg_rgb = _argb_int_to_rgb(int(obj["pageColor"])) if "pageColor" in obj else default_bg

            images: List[ImageElement] = []
            if include_images:
                for elem in obj.get("pageElement") or []:
                    if elem.get("isDelete"):
                        continue
                    et = elem.get("elementType")
                    if et != 1:
                        unknown_elems[str(et)] = unknown_elems.get(str(et), 0) + 1
                        continue
                    fname = (elem.get("filePath") or "").split("/")[-1]
                    zpath = f"files/{fname}"
                    if zpath not in names:
                        continue
                    pw = float(elem.get("width", 0.0)) * hw_w
                    ph = float(elem.get("height", 0.0)) * hw_h
                    if pw > 0.0 and ph > 0.0:
                        images.append(
                            ImageElement(
                                filename=fname,
                                data=z.read(zpath),
                                x=float(elem.get("positionX", 0.0)) * hw_w,
                                y=float(elem.get("positionY", 0.0)) * hw_h,
                                w=pw,
                                h=ph,
                                angle_rad=float(elem.get("angle", 0.0)),
                                z_order=int(elem.get("positionZ", 0)),
                            )
                        )
                images.sort(key=lambda im: im.z_order)

            strokes: List[Stroke] = []
            for att in obj.get("attachment") or []:
                if att.get("isDelete") or att.get("attachType") != 0:
                    continue
                fname = (att.get("filePath") or "").split("/")[-1]
                zpath = f"files/{fname}"
                if zpath in names:
                    strokes.extend(parse_pencilengine_bin(z.read(zpath), width_factor=width_factor))

            thumb_bytes = None
            tpath = obj.get("thumbnail") or ""
            if tpath:
                tfname = tpath.split("/")[-1]
                if f"files/{tfname}" in names:
                    thumb_bytes = z.read(f"files/{tfname}")

            pdf_bg = None
            bg_image = None
            bkg_id = obj.get("bkgAttachmentId") or None
            if bkg_id and bkg_id in pdf_attachments:
                pdf_bg = PdfBackground(pdf_id=bkg_id, page_index=int(obj.get("bkgAttachmentIndex") or 0))
            elif include_images and bkg_id and bkg_id in bg_image_attachments:
                bg_fname, bg_bytes = bg_image_attachments[bkg_id]
                bg_image = ImageElement(
                    filename=bg_fname,
                    data=bg_bytes,
                    x=0.0,
                    y=0.0,
                    w=hw_w,
                    h=hw_h,
                    angle_rad=0.0,
                    z_order=-1,
                )

            pages.append(
                NotePage(
                    page_number=pnum,
                    width=hw_w,
                    height=hw_h,
                    bg_rgb=bg_rgb,
                    strokes=strokes,
                    images=images,
                    pdf_bg=pdf_bg,
                    bg_image=bg_image,
                    thumbnail=thumb_bytes,
                )
            )

        if unknown_elems:
            warnings.append(f"Skipped unsupported Huawei pageElement types: {unknown_elems}")

    return NoteDocument(
        title=title,
        pages=pages,
        pdf_attachments=pdf_attachments,
        source_format="hinote",
        source_note_id=note_id,
        warnings=warnings,
    )


def write_hinote(doc: NoteDocument, out_path: Path) -> dict:
    """Write a unified IR NoteDocument to a Huawei Notes (.hinote) archive."""
    now_ms = int(time.time() * 1000)
    note_id = uuidlib.uuid4().hex
    default_ori = 1 if (not doc.pages or doc.pages[0].is_landscape) else 0
    default_ratio = (
        (doc.pages[0].height / doc.pages[0].width) if (doc.pages and doc.pages[0].width > 0) else 0.625
    )
    if default_ori == 0 and default_ratio > 1.0:
        default_ratio = 1.0 / default_ratio
    default_color = _rgb_to_argb_int(doc.pages[0].bg_rgb) if doc.pages else -1

    # Group PDF background pages per source pdf_id and impose to exact page aspect ratio
    # so Huawei Notes' centered PDF background aligns 1:1 with stroke coordinates.
    pdf_groups: Dict[str, List[Tuple[int, float, float, Tuple[float, float, float]]]] = {}
    page_pdf_map: Dict[int, Tuple[str, int]] = {}  # page_idx -> (hw_att_id, imposed_0based_idx)
    pdf_hw_att_ids: Dict[str, str] = {}

    for p_idx, page in enumerate(doc.pages):
        if page.pdf_bg and page.pdf_bg.pdf_id in doc.pdf_attachments:
            pid = page.pdf_bg.pdf_id
            if pid not in pdf_hw_att_ids:
                pdf_hw_att_ids[pid] = uuidlib.uuid4().hex
                pdf_groups[pid] = []
            # Use standard A4-scaled PDF points preserving page aspect ratio
            long_pt = 841.91
            s_pt = long_pt / max(page.width, page.height, 1.0)
            w_pt = page.width * s_pt
            h_pt = page.height * s_pt
            out_idx = len(pdf_groups[pid])
            pdf_groups[pid].append((page.pdf_bg.page_index, w_pt, h_pt, page.bg_rgb))
            page_pdf_map[p_idx] = (pdf_hw_att_ids[pid], out_idx)

    zip_entries: Dict[str, bytes] = {}
    root_attachments = []
    root_file_list = []

    for pid, specs in pdf_groups.items():
        hw_att_id = pdf_hw_att_ids[pid]
        pdf_bytes = impose_pdf_pages(doc.pdf_attachments[pid], specs)
        fname = f"{hw_att_id}_pdf.pdf"
        zip_entries[f"files/{fname}"] = pdf_bytes
        root_file_list.append({"hash": hashlib.sha256(pdf_bytes).hexdigest(), "name": fname})
        root_attachments.append(
            {
                "attachType": 3,
                "cloudSyncState": 0,
                "createTime": now_ms,
                "data1": '{"synDataTpye":"memonote"}',
                "filePath": f"/data/data/com.huawei.hinote/files/importfiles/{fname}",
                "id": hw_att_id,
                "isDelete": 0,
                "modifiedTime": now_ms,
                "notesId": note_id,
                "playbackProgress": 0,
            }
        )

    root_content = {
        "outLineAttachment": [],
        "recordItemEntities": [],
        "attachment": root_attachments,
        "background": "base1",
        "cloudSyncState": 0,
        "createTime": now_ms,
        "data1": '{"originDeviceType":"tablet","isContentCover":"0"}',
        "deleteTag": 0,
        "deleteTime": 0,
        "extendFields": "hinote_1.0.6",
        "hasCover": 0,
        "id": note_id,
        "isFavorite": 0,
        "isTop": 0,
        "modifiedTime": now_ms,
        "noteIcon": "fresh_1",
        "noteTitle": doc.title or "Untitled",
        "noteType": 100,
        "pageColor": default_color,
        "pageOrientation": default_ori,
        "pageRatio": round(default_ratio, 6),
    }
    root_json = json.dumps({"customNoteContent": root_content, "fileList": root_file_list}, ensure_ascii=False).encode("utf-8")
    zip_entries[f"{note_id}.jhinote"] = gzip.compress(root_json)

    total_strokes = 0
    total_images = 0
    pdf_bg_pages = 0

    for p_idx, page in enumerate(doc.pages):
        page_id = uuidlib.uuid4().hex
        is_land = page.width >= page.height
        ori = 1 if is_land else 0
        hw_w = 1000.0
        hw_h = 1000.0 * (page.height / max(page.width, 1.0))
        ratio = (hw_h / hw_w) if ori == 1 else (hw_w / hw_h)
        sx = hw_w / max(page.width, 1.0)
        sy = hw_h / max(page.height, 1.0)

        page_file_list = []
        page_attachments = []
        page_elements = []

        # If page has a full-page background image (e.g., from Notein LocalUriPaperTheme),
        # place it as a bottom-layer image element so nothing is lost.
        all_images: List[ImageElement] = []
        if page.bg_image is not None:
            all_images.append(
                ImageElement(
                    filename=page.bg_image.filename,
                    data=page.bg_image.data,
                    x=0.0,
                    y=0.0,
                    w=page.width,
                    h=page.height,
                    angle_rad=0.0,
                    z_order=-10,
                )
            )
        all_images.extend(page.images)

        for img_idx, img in enumerate(all_images):
            ext = detect_image_ext(img.data)
            img_uuid = uuidlib.uuid4().hex
            fname = f"{img_uuid}{ext}"
            zip_entries[f"files/{fname}"] = img.data
            page_file_list.append({"hash": hashlib.sha256(img.data).hexdigest(), "name": fname})
            page_elements.append(
                {
                    "angle": float(img.angle_rad),
                    "cloudSyncState": 0,
                    "createTime": now_ms + img_idx,
                    "data1": '{"sourceDpi":"0","type":"0","stretchSplits":"null"}',
                    "elementType": 1,
                    "filePath": f"/data/data/com.huawei.hinote/files/image/{fname}",
                    "height": float(img.h / max(page.height, 1.0)),
                    "id": str(uuidlib.uuid4()),
                    "isDelete": 0,
                    "modifiedTime": now_ms + img_idx,
                    "notePageId": page_id,
                    "notesId": note_id,
                    "positionX": float(img.x / max(page.width, 1.0)),
                    "positionY": float(img.y / max(page.height, 1.0)),
                    "positionZ": img_idx,
                    "width": float(img.w / max(page.width, 1.0)),
                }
            )
            total_images += 1

        if page.strokes:
            bin_bytes = encode_pencilengine_bin(page.strokes, scale_x=sx, scale_y=sy)
            bin_name = f"{page_id}.bin"
            zip_entries[f"files/{bin_name}"] = bin_bytes
            page_file_list.append({"hash": hashlib.sha256(bin_bytes).hexdigest(), "name": bin_name})
            page_attachments.append(
                {
                    "attachType": 0,
                    "cloudSyncState": 0,
                    "createTime": now_ms,
                    "data1": '{"synDataTpye":"memopage"}',
                    "filePath": f"/data/data/com.huawei.hinote/files/hwFile/{bin_name}",
                    "id": uuidlib.uuid4().hex,
                    "isDelete": 0,
                    "modifiedTime": now_ms,
                    "notePageId": page_id,
                    "notesId": note_id,
                    "playbackProgress": 0,
                }
            )
            total_strokes += len(page.strokes)

        # Thumbnail
        thumb_bytes = page.thumbnail if (page.thumbnail and page.thumbnail.startswith(b"\xff\xd8\xff")) else TINY_WHITE_JPG
        thumb_name = f"{page_id}.jpg"
        zip_entries[f"files/{thumb_name}"] = thumb_bytes
        page_file_list.append({"hash": hashlib.sha256(thumb_bytes).hexdigest(), "name": thumb_name})

        page_obj = {
            "pageBookMarks": [],
            "attachment": page_attachments,
            "background": "base1",
            "bkgAttachmentIndex": 0,
            "cloudSyncState": 0,
            "createTime": now_ms + p_idx,
            "id": page_id,
            "isDelete": 0,
            "lastPageTag": 0,
            "modifiedTime": now_ms + p_idx,
            "notesId": note_id,
            "pageColor": _rgb_to_argb_int(page.bg_rgb),
            "pageElement": page_elements,
            "pageNumber": p_idx + 1,
            "pageOrientation": ori,
            "pageRatio": round(ratio, 6),
            "pageType": 1,
            "thumbnail": f"/data/data/com.huawei.hinote/files/thumbnail/{thumb_name}",
        }
        if p_idx in page_pdf_map:
            hw_pdf_id, bkg_idx = page_pdf_map[p_idx]
            page_obj["bkgAttachmentId"] = hw_pdf_id
            page_obj["bkgAttachmentIndex"] = bkg_idx
            pdf_bg_pages += 1

        p_json = json.dumps({"customNotePageContent": page_obj, "fileList": page_file_list}, ensure_ascii=False).encode("utf-8")
        zip_entries[f"pages/{page_id}.jhinote"] = gzip.compress(p_json)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in zip_entries.items():
            zf.writestr(name, data)

    return {
        "format": "hinote",
        "title": doc.title,
        "pages": len(doc.pages),
        "pdf_bg_pages": pdf_bg_pages,
        "strokes": total_strokes,
        "images": total_images,
        "output_bytes": out_path.stat().st_size,
    }


def verify_hinote(path: Path) -> dict:
    """Verify a .hinote archive can be cleanly opened and round-trip parsed."""
    if not path.exists() or path.stat().st_size == 0:
        raise ValueError("Output .hinote file missing or empty")
    with zipfile.ZipFile(path, "r") as z:
        bad = z.testzip()
        if bad is not None:
            raise ValueError(f"Corrupted ZIP entry: {bad}")
    doc = read_hinote(path)
    return {
        "verified": True,
        "format": "hinote",
        "title": doc.title,
        "pages": len(doc.pages),
        "pdf_bg_pages": sum(1 for p in doc.pages if p.pdf_bg is not None),
        "strokes": sum(len(p.strokes) for p in doc.pages),
        "images": sum(len(p.images) for p in doc.pages),
        "size_mb": round(path.stat().st_size / (1024 * 1024), 2),
    }
