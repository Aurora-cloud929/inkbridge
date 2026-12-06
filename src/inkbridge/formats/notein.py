"""
Notein 一笔记 (.in) Reader, Writer, and Verifier.

Supports:
  - Unencrypted ZIP + Android Room SQLite 3 database (user_version=33)
  - Pressure-sensitive vector strokes (StrokeEntity JSON with x, y, p, action)
  - Native editable floating images (ImageEntity + note_image_<uuid>.<ext>, rotation in degrees)
  - Lossless vector PDF page backgrounds (PdfPaperTheme + PdfInfoEntity + note_local_uri_theme_*.pdf)
  - Custom image page backgrounds (LocalUriPaperTheme) and paper colors (ColorPaperTheme)
"""

from __future__ import annotations

import json
import math
import shutil
import sqlite3
import tempfile
import time
import uuid as uuidlib
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..ir import ImageElement, NoteDocument, NotePage, PdfBackground, Stroke, StrokePoint
from ..pdf_utils import detect_image_ext, impose_pdf_pages
from .notein_schema import (
    NOTEIN_DDL,
    NOTEIN_EXTRA_VERSION,
    NOTEIN_ROOM_IDENTITY_HASH,
    NOTEIN_USER_VERSION,
)

NOTEIN_LONG_EDGE = 1754.0  # Notein standard A4 long edge (1240 x 1754)


def _blank_lambda_theme(color_int: int, ori: str, width: float, height: float) -> dict:
    """Build a Notein-native blank solid-color LambdaPaperTheme.

    Notein does not paint a bare top-level ``ColorPaperTheme`` (it renders a
    grey fallback card); real Notein notebooks always wrap ``ColorPaperTheme``
    inside ``LambdaPaperTheme`` with ``category`` and a ``paperStyle``.  Using
    ``NewLinePaperStyle`` with ``foregroundAlpha=0.0`` and ``topPadding`` past
    the page bottom renders crisp solid-color blank paper with zero lines.
    """
    short_edge = float(min(width, height))
    long_edge = float(max(width, height))
    return {
        "type": "com.orion.notein.domain.models.papertheme.LambdaPaperTheme",
        "baseTheme": {
            "type": "com.orion.notein.domain.models.papertheme.ColorPaperTheme",
            "color": color_int,
        },
        "category": {"id": 4097, "name": "基本"},
        "name": "",
        "orientation": ori,
        "paperStyle": {
            "type": "com.orion.notein.domain.models.papertheme.paperstyle.NewLinePaperStyle",
            "foregroundAlpha": 0.0,
            "requiredItemSpace": long_edge,
            "bottomPadding": 0.0,
            "leftPadding": 0.0,
            "paperHeight": long_edge,
            "paperWidth": short_edge,
            "rightPadding": 0.0,
            "topPadding": long_edge + 100.0,
        },
    }


def _argb_int_to_rgba(val: int) -> Tuple[float, float, float, float]:
    u = val & 0xFFFFFFFF
    return (
        ((u >> 16) & 0xFF) / 255.0,
        ((u >> 8) & 0xFF) / 255.0,
        (u & 0xFF) / 255.0,
        ((u >> 24) & 0xFF) / 255.0,
    )


def _rgba_to_argb_int(rgba: Tuple[float, float, float, float]) -> int:
    r = max(0, min(255, round(rgba[0] * 255)))
    g = max(0, min(255, round(rgba[1] * 255)))
    b = max(0, min(255, round(rgba[2] * 255)))
    a = max(0, min(255, round(rgba[3] * 255)))
    u = (a << 24) | (r << 16) | (g << 8) | b
    return u - 0x100000000 if u >= 0x80000000 else u


def _page_canvas_size(paper_spec: dict, orientation: str) -> Tuple[float, float]:
    w = float(paper_spec.get("preciseWidth") or paper_spec.get("width") or 1240.0)
    h = float(paper_spec.get("preciseHeight") or paper_spec.get("height") or 1754.0)
    # Notein stores paper_spec in portrait (short, long) and swaps for HORIZONTAL!
    if orientation.upper() == "HORIZONTAL" and h > w:
        return (h, w)
    if orientation.upper() == "VERTICAL" and w > h:
        return (h, w)
    return (w, h)


def read_notein(
    path: Path,
    *,
    page_filter: Optional[List[int]] = None,
    include_images: bool = True,
) -> NoteDocument:
    """Read a Notein (.in) archive into the unified IR."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="inkbridge_notein_"))
    try:
        with zipfile.ZipFile(path, "r") as z:
            z.extractall(tmp_dir)
            zip_names = set(z.namelist())

        meta_file = tmp_dir / "note_meta.json"
        meta = json.loads(meta_file.read_text(encoding="utf-8")) if meta_file.exists() else {}
        title = meta.get("title") or path.stem
        note_id = str(meta.get("id") or "")

        db_candidates = list(tmp_dir.glob("note_database_*_db"))
        if not db_candidates:
            raise ValueError(f"No Notein SQLite database found inside {path}")
        db_file = db_candidates[0]

        con = sqlite3.connect(str(db_file))
        con.row_factory = sqlite3.Row
        cur = con.cursor()

        nc_row = cur.execute("SELECT * FROM NoteContentEntity LIMIT 1").fetchone()
        if nc_row is not None:
            page_ids = json.loads(nc_row["page_list"] or "[]")
            if not note_id:
                note_id = str(nc_row["id"] or "")
        else:
            page_ids = [r["id"] for r in cur.execute("SELECT id FROM PageEntity ORDER BY creation_time").fetchall()]

        # Load PdfInfoEntity map
        pdf_attachments: Dict[str, bytes] = {}
        pdf_path_to_id: Dict[str, str] = {}
        for row in cur.execute("SELECT * FROM PdfInfoEntity").fetchall():
            pdf_basename = (row["pdf_path"] or "").split("/")[-1]
            cand = tmp_dir / f"note_local_uri_theme_{pdf_basename}"
            if not cand.exists():
                cand = tmp_dir / pdf_basename
            if cand.exists():
                pdf_attachments[row["id"]] = cand.read_bytes()
                pdf_path_to_id[pdf_basename] = row["id"]

        page_rows = {r["id"]: dict(r) for r in cur.execute("SELECT * FROM PageEntity").fetchall()}

        # Group strokes and images by page_id
        strokes_by_page: Dict[str, List[Stroke]] = {}
        for row in cur.execute("SELECT page_id, creation_time, record_json FROM StrokeEntity ORDER BY creation_time").fetchall():
            rj = row["record_json"]
            if not rj:
                continue
            obj = json.loads(rj)
            raw_pts = obj.get("points") or []
            if not raw_pts:
                continue
            pts = [
                StrokePoint(
                    x=float(pt["x"]),
                    y=float(pt["y"]),
                    pressure=max(0.05, min(1.5, float(pt.get("p", 0.75)))),
                )
                for pt in raw_pts
                if "x" in pt and "y" in pt
            ]
            if not pts:
                continue
            stype = int(obj.get("type", 0))
            rgba = _argb_int_to_rgba(int(obj.get("color", -16777216)))
            pen_type = "highlighter" if (rgba[3] < 0.75 or stype == 2) else ("ballpoint" if stype == 1 else "fountain")
            strokes_by_page.setdefault(row["page_id"], []).append(
                Stroke(
                    points=pts,
                    width=max(0.5, float(obj.get("width", 4.0))),
                    rgba=rgba,
                    pen_type=pen_type,
                    created_ms=int(obj.get("creationTime") or row["creation_time"] or 0),
                )
            )

        images_by_page: Dict[str, List[ImageElement]] = {}
        if include_images:
            for row in cur.execute("SELECT * FROM ImageEntity ORDER BY layer, creation_time").fetchall():
                uri_base = (row["uri"] or "").split("/")[-1]
                cand = tmp_dir / f"note_image_{uri_base}"
                if not cand.exists():
                    # Try matching by id prefix
                    matches = list(tmp_dir.glob(f"note_image_{row['id']}*"))
                    cand = matches[0] if matches else (tmp_dir / uri_base)
                if not cand.exists():
                    continue
                bounds = json.loads(row["bounds"]) if row["bounds"] else {}
                left = float(row["left"] if row["left"] is not None else bounds.get("left", 0.0))
                top = float(row["top"] if row["top"] is not None else bounds.get("top", 0.0))
                right = float(row["right"] if row["right"] is not None else bounds.get("right", 0.0))
                bottom = float(row["bottom"] if row["bottom"] is not None else bounds.get("bottom", 0.0))
                w = right - left
                h = bottom - top
                if w > 0.0 and h > 0.0:
                    rot_deg = float(row["rotation"] or 0.0)
                    images_by_page.setdefault(row["page_id"], []).append(
                        ImageElement(
                            filename=uri_base or cand.name,
                            data=cand.read_bytes(),
                            x=left,
                            y=top,
                            w=w,
                            h=h,
                            angle_rad=math.radians(rot_deg),
                            z_order=int(row["layer"] or 0),
                        )
                    )

        con.close()

        pages: List[NotePage] = []
        for idx, pid in enumerate(page_ids, start=1):
            if page_filter is not None and idx not in page_filter:
                continue
            prow = page_rows.get(pid)
            if not prow:
                continue
            spec = json.loads(prow["paper_spec"] or "{}")
            ori = prow["page_orientation"] or "VERTICAL"
            cw, ch = _page_canvas_size(spec, ori)

            bg_rgb = (1.0, 1.0, 1.0)
            pdf_bg = None
            bg_img = None

            theme = json.loads(prow["paper_theme"] or "{}")
            ttype = theme.get("type", "")
            base_theme = theme.get("baseTheme") or {}
            if "color" in base_theme:
                rgba = _argb_int_to_rgba(int(base_theme["color"]))
                bg_rgb = rgba[:3]
            elif "color" in theme:
                rgba = _argb_int_to_rgba(int(theme["color"]))
                bg_rgb = rgba[:3]

            if ttype.endswith("PdfPaperTheme"):
                pinfo = theme.get("pdfInfo") or {}
                pdf_id = pinfo.get("id") or ""
                pdf_base = (pinfo.get("pdfPath") or "").split("/")[-1]
                if pdf_id not in pdf_attachments and pdf_base:
                    cand = tmp_dir / f"note_local_uri_theme_{pdf_base}"
                    if cand.exists():
                        pdf_id = pdf_id or pdf_path_to_id.get(pdf_base) or uuidlib.uuid4().hex
                        pdf_attachments[pdf_id] = cand.read_bytes()
                if pdf_id in pdf_attachments:
                    pdf_bg = PdfBackground(pdf_id=pdf_id, page_index=int(theme.get("pageNum") or 0))
            elif ttype.endswith("LocalUriPaperTheme"):
                uri_base = (theme.get("uri") or "").split("/")[-1]
                cand = tmp_dir / f"note_local_uri_theme_{uri_base}"
                if cand.exists():
                    bg_img = ImageElement(
                        filename=uri_base,
                        data=cand.read_bytes(),
                        x=0.0,
                        y=0.0,
                        w=cw,
                        h=ch,
                        angle_rad=0.0,
                        z_order=-10,
                    )

            pages.append(
                NotePage(
                    page_number=idx,
                    width=cw,
                    height=ch,
                    bg_rgb=bg_rgb,
                    strokes=strokes_by_page.get(pid, []),
                    images=images_by_page.get(pid, []),
                    pdf_bg=pdf_bg,
                    bg_image=bg_img,
                )
            )

        return NoteDocument(
            title=title,
            pages=pages,
            pdf_attachments=pdf_attachments,
            source_format="notein",
            source_note_id=note_id,
        )
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def write_notein(doc: NoteDocument, out_path: Path) -> dict:
    """Write a unified IR NoteDocument to a Room-v33 compliant Notein (.in) archive."""
    now_ms = int(time.time() * 1000)
    note_uuid = str(uuidlib.uuid4())
    user_uuid = str(uuidlib.uuid4())
    default_page_uuid = str(uuidlib.uuid4())

    tmp_dir = Path(tempfile.mkdtemp(prefix="inkbridge_notein_out_"))
    try:
        db_name = f"note_database_note_{note_uuid}_db"
        db_path = tmp_dir / db_name
        con = sqlite3.connect(str(db_path))
        cur = con.cursor()
        cur.execute("PRAGMA journal_mode=DELETE")
        for stmt in NOTEIN_DDL:
            cur.execute(stmt)
        cur.execute(f"PRAGMA user_version = {NOTEIN_USER_VERSION}")
        cur.execute("INSERT INTO android_metadata (locale) VALUES (?)", ("zh_CN_#Hans",))
        cur.execute(
            "INSERT INTO room_master_table (id, identity_hash) VALUES (42, ?)",
            (NOTEIN_ROOM_IDENTITY_HASH,),
        )

        # Standard layers
        cur.execute(
            "INSERT INTO PageLayerEntity (id, note_id, visible, extras, name) VALUES (?, ?, 1, NULL, NULL)",
            ("paper_theme", note_uuid),
        )
        cur.execute(
            "INSERT INTO PageLayerEntity (id, note_id, visible, extras, name) VALUES (?, ?, 1, NULL, NULL)",
            ("default", note_uuid),
        )

        # Group PDF backgrounds per source pdf_id and impose to exact canvas aspect ratio
        # so Notein's PdfPaperTheme fits 1:1 with all strokes and margin notes.
        pdf_groups: Dict[str, List[Tuple[int, float, float, Tuple[float, float, float]]]] = {}
        page_pdf_map: Dict[int, Tuple[str, str, int]] = {}  # p_idx -> (pdf_info_id, pdf_filename, imposed_0based_idx)
        pdf_info_meta: Dict[str, Tuple[str, str]] = {}  # src_pdf_id -> (pdf_info_id, pdf_filename)

        for p_idx, page in enumerate(doc.pages):
            if page.pdf_bg and page.pdf_bg.pdf_id in doc.pdf_attachments:
                src_pid = page.pdf_bg.pdf_id
                if src_pid not in pdf_info_meta:
                    info_id = str(uuidlib.uuid4())
                    pdf_fname = f"{uuidlib.uuid4()}.pdf"
                    pdf_info_meta[src_pid] = (info_id, pdf_fname)
                    pdf_groups[src_pid] = []
                info_id, pdf_fname = pdf_info_meta[src_pid]
                long_pt = 841.91
                s_pt = long_pt / max(page.width, page.height, 1.0)
                out_idx = len(pdf_groups[src_pid])
                pdf_groups[src_pid].append((page.pdf_bg.page_index, page.width * s_pt, page.height * s_pt, page.bg_rgb))
                page_pdf_map[p_idx] = (info_id, pdf_fname, out_idx)

        zip_extra_files: Dict[str, bytes] = {}
        for src_pid, specs in pdf_groups.items():
            info_id, pdf_fname = pdf_info_meta[src_pid]
            imposed = impose_pdf_pages(doc.pdf_attachments[src_pid], specs)
            zip_extra_files[f"note_local_uri_theme_{pdf_fname}"] = imposed
            cur.execute(
                "INSERT INTO PdfInfoEntity (id, pdf_path, tn_path, password) VALUES (?, ?, '', NULL)",
                (info_id, f"/data/user/0/com.orion.notein/files/documents/{pdf_fname}"),
            )

        page_uuids: List[str] = []
        total_strokes = 0
        total_images = 0
        pdf_bg_pages = 0

        # Insert default template page (not in page_list, required by NoteContentEntity.default_page_id)
        def_spec = json.dumps(
            {
                "height": 1754,
                "iconHorizontal": 2131233024,
                "iconVertical": 2131233025,
                "info": "210 x 297mm",
                "isPercentage": False,
                "name": "A4",
                "preciseHeight": 1753.937,
                "preciseWidth": 1240.1575,
                "width": 1240,
            },
            ensure_ascii=False,
        )
        def_theme = json.dumps(
            _blank_lambda_theme(-1, "VERTICAL", 1240.0, 1754.0),
            ensure_ascii=False,
        )
        cur.execute(
            """INSERT INTO PageEntity (
                id, note_id, paper_spec, page_orientation, paper_theme,
                padding_color, paper_padding, padding_style_json,
                creation_time, last_modification_time, tn_path, unbounded,
                source, recover_note_id, recover_note_title, recover_index,
                is_in_trash_bin, history_page_id_list, rotation_direction_index,
                is_bookmarked, bookmark_time
            ) VALUES (?, ?, ?, 'VERTICAL', ?, 0, '{"bottom":0,"left":0,"right":0,"top":0}', NULL,
                      ?, ?, ?, 0, 1, '', '', -1, 0, NULL, 0, 0, 0)""",
            (
                default_page_uuid,
                note_uuid,
                def_spec,
                def_theme,
                now_ms,
                now_ms,
                f"/storage/emulated/0/Android/data/com.orion.notein/files/{note_uuid}_{default_page_uuid}",
            ),
        )

        for p_idx, page in enumerate(doc.pages):
            page_uuid = str(uuidlib.uuid4())
            page_uuids.append(page_uuid)

            is_land = page.width >= page.height
            ori = "HORIZONTAL" if is_land else "VERTICAL"
            scale = NOTEIN_LONG_EDGE / max(page.width, page.height, 1.0)
            cw = page.width * scale
            ch = page.height * scale
            # paper_spec always stores (short_edge as width, long_edge as height)
            spec_w = round(min(cw, ch))
            spec_h = round(max(cw, ch))
            color_int = _rgba_to_argb_int((*page.bg_rgb, 1.0))

            if p_idx in page_pdf_map:
                info_id, pdf_fname, pdf_pg_idx = page_pdf_map[p_idx]
                spec_name = "PDF"
                paper_theme = {
                    "type": "com.orion.notein.domain.models.papertheme.PdfPaperTheme",
                    "name": "",
                    "orientation": ori,
                    "pageNum": pdf_pg_idx,
                    "pdfInfo": {
                        "id": info_id,
                        "pdfPath": f"/data/user/0/com.orion.notein/files/documents/{pdf_fname}",
                        "tnPath": "",
                    },
                }
                pdf_bg_pages += 1
            elif page.bg_image is not None:
                ext = detect_image_ext(page.bg_image.data)
                bg_fname = f"{uuidlib.uuid4()}{ext}"
                zip_extra_files[f"note_local_uri_theme_{bg_fname}"] = page.bg_image.data
                spec_name = "自定义图片"
                paper_theme = {
                    "type": "com.orion.notein.domain.models.papertheme.LocalUriPaperTheme",
                    "baseTheme": {
                        "type": "com.orion.notein.domain.models.papertheme.ColorPaperTheme",
                        "color": color_int,
                    },
                    "category": {"id": 4100, "name": "自定义图片"},
                    "name": "自定义",
                    "orientation": ori,
                    "tnUri": f"/data/user/0/com.orion.notein/files/documents/{bg_fname}",
                    "uri": f"/data/user/0/com.orion.notein/files/documents/{bg_fname}",
                }
            else:
                spec_name = "A4"
                paper_theme = _blank_lambda_theme(color_int, ori, cw, ch)

            paper_spec = {
                "height": spec_h,
                "iconHorizontal": 2131233390,
                "iconVertical": 2131233391,
                "info": "",
                "isPercentage": False,
                "name": spec_name,
                "preciseHeight": float(max(cw, ch)),
                "preciseWidth": float(min(cw, ch)),
                "width": spec_w,
            }

            cur.execute(
                """INSERT INTO PageEntity (
                    id, note_id, paper_spec, page_orientation, paper_theme,
                    padding_color, paper_padding, padding_style_json,
                    creation_time, last_modification_time, tn_path, unbounded,
                    source, recover_note_id, recover_note_title, recover_index,
                    is_in_trash_bin, history_page_id_list, rotation_direction_index,
                    is_bookmarked, bookmark_time
                ) VALUES (?, ?, ?, ?, ?, 0, '{"bottom":0,"left":0,"right":0,"top":0}', NULL,
                          ?, ?, ?, 0, 2, '', '', -1, 0, NULL, 0, 0, 0)""",
                (
                    page_uuid,
                    note_uuid,
                    json.dumps(paper_spec, ensure_ascii=False),
                    ori,
                    json.dumps(paper_theme, ensure_ascii=False),
                    now_ms + p_idx,
                    now_ms + p_idx,
                    f"/storage/emulated/0/Android/data/com.orion.notein/files/{note_uuid}_{page_uuid}",
                ),
            )

            # Floating editable images
            for img_idx, img in enumerate(page.images):
                img_id = str(uuidlib.uuid4())
                ext = detect_image_ext(img.data)
                img_fname = f"{img_id}{ext}"
                zip_extra_files[f"note_image_{img_fname}"] = img.data
                left = float(img.x * scale)
                top = float(img.y * scale)
                right = float((img.x + img.w) * scale)
                bottom = float((img.y + img.h) * scale)
                bounds_json = json.dumps({"bottom": bottom, "left": left, "right": right, "top": top})
                rot_deg = float(math.degrees(img.angle_rad))
                cur.execute(
                    """INSERT INTO ImageEntity (
                        id, uri, layer, layer_id, bounds, rotation, page_id,
                        creation_time, last_modification_time, left, top, right, bottom, fixed
                    ) VALUES (?, ?, ?, 'default', ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)""",
                    (
                        img_id,
                        f"/data/user/0/com.orion.notein/files/images/{note_uuid}/{img_fname}",
                        img_idx,
                        bounds_json,
                        rot_deg,
                        page_uuid,
                        now_ms + img_idx,
                        now_ms + img_idx,
                        left,
                        top,
                        right,
                        bottom,
                    ),
                )
                total_images += 1

            # Pressure-sensitive vector strokes
            for s_idx, st in enumerate(page.strokes):
                if not st.points:
                    continue
                pts = list(st.points)
                if len(pts) == 1:
                    pts.append(StrokePoint(pts[0].x + 0.1, pts[0].y + 0.1, pts[0].pressure))
                s_id = str(uuidlib.uuid4())
                s_time = st.created_ms or (now_ms + s_idx)
                s_width = max(0.5, float(st.width * scale))
                s_color = _rgba_to_argb_int(st.rgba)
                s_type = 1 if st.pen_type == "ballpoint" else (2 if st.pen_type == "highlighter" else 0)

                npts = len(pts)
                j_pts = []
                min_x = float("inf")
                min_y = float("inf")
                max_x = float("-inf")
                max_y = float("-inf")
                for i, pt in enumerate(pts):
                    px = float(pt.x * scale)
                    py = float(pt.y * scale)
                    pr = max(0.05, min(1.0, float(pt.pressure)))
                    act = 0 if i == 0 else (1 if i == npts - 1 else 2)
                    j_pts.append({"x": round(px, 4), "y": round(py, 4), "p": round(pr, 4), "action": act})
                    if px < min_x:
                        min_x = px
                    if py < min_y:
                        min_y = py
                    if px > max_x:
                        max_x = px
                    if py > max_y:
                        max_y = py

                pad = s_width * 0.6
                b_left = min_x - pad
                b_top = min_y - pad
                b_right = max_x + pad
                b_bottom = max_y + pad
                rec_json = json.dumps(
                    {
                        "id": s_id,
                        "type": s_type,
                        "color": s_color,
                        "width": round(s_width, 4),
                        "points": j_pts,
                        "bounds": {"left": b_left, "top": b_top, "right": b_right, "bottom": b_bottom},
                        "layerId": "default",
                        "creationTime": s_time,
                    },
                    separators=(",", ":"),
                )
                cur.execute(
                    """INSERT INTO StrokeEntity (
                        id, page_id, layer_id, creation_time, record_json,
                        ink_stroke_json, left, top, right, bottom, ink_stroke_blob
                    ) VALUES (?, ?, 'default', ?, ?, NULL, ?, ?, ?, ?, NULL)""",
                    (s_id, page_uuid, s_time, rec_json, b_left, b_top, b_right, b_bottom),
                )
                total_strokes += 1

        cur.execute(
            """INSERT INTO NoteContentEntity (
                id, page_list, page_layer_list, outline_list, default_page_id,
                pdf_info_id, saved_page_index, activated_page_layer_id, zoom,
                unbounded_page_offset_x, unbounded_page_offset_y, page_offset_json,
                unbounded_note, creation_time, last_modification_time, extras
            ) VALUES (?, ?, '["paper_theme","default"]', '[]', ?, NULL, 0, 'default', 1.0,
                      0.0, 0.0, '{"offset_x":0,"offset_y":0}', 0, ?, ?, '{}')""",
            (note_uuid, json.dumps(page_uuids), default_page_uuid, now_ms, now_ms),
        )
        con.commit()
        con.close()

        first_page_uuid = page_uuids[0] if page_uuids else default_page_uuid
        note_meta = {
            "creationTime": now_ms,
            "favorite": False,
            "id": note_uuid,
            "inTrashBin": False,
            "lastModificationTime": now_ms,
            "lastOpenedTime": now_ms,
            "lockAdded": False,
            "title": doc.title or "Untitled",
            "tnHeight": 325,
            "tnPath": f"/storage/emulated/0/Android/data/com.orion.notein/files/{note_uuid}_{first_page_uuid}",
            "tnWidth": 230,
            "totalPagesCount": len(page_uuids),
            "unboundedNote": False,
            "userId": user_uuid,
            "usingOwnPdf": bool(pdf_groups),
        }

        out_path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.write(db_path, arcname=db_name)
            zf.writestr("note_meta.json", json.dumps(note_meta, ensure_ascii=False))
            zf.writestr("note_extra.json", json.dumps({"OooO00o": NOTEIN_EXTRA_VERSION, "OooO0O0": NOTEIN_USER_VERSION}))
            zf.writestr("note_in_flag.json", json.dumps({"OooO00o": True, "OooO0O0": True, "OooO0OO": True, "OooO0Oo": True, "OooO0o0": False}))
            zf.writestr("note_label.json", json.dumps({"note_labels": [], "page_id_to_labels_map": {}}))
            zf.writestr("notepdf_lost_info.json", b"")
            for name, blob in zip_extra_files.items():
                zf.writestr(name, blob)

        return {
            "format": "notein",
            "title": doc.title,
            "pages": len(doc.pages),
            "pdf_bg_pages": pdf_bg_pages,
            "strokes": total_strokes,
            "images": total_images,
            "output_bytes": out_path.stat().st_size,
        }
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


def verify_notein(path: Path) -> dict:
    """Verify a Notein .in archive has valid Room v33 schema and parses cleanly."""
    if not path.exists() or path.stat().st_size == 0:
        raise ValueError("Output .in file missing or empty")
    with zipfile.ZipFile(path, "r") as z:
        bad = z.testzip()
        if bad is not None:
            raise ValueError(f"Corrupted ZIP entry: {bad}")
        names = set(z.namelist())
        if "note_meta.json" not in names:
            raise ValueError("Missing note_meta.json")
        if not any(n.startswith("note_database_") and n.endswith("_db") for n in names):
            raise ValueError("Missing Notein SQLite database")
    doc = read_notein(path)
    return {
        "verified": True,
        "format": "notein",
        "title": doc.title,
        "pages": len(doc.pages),
        "pdf_bg_pages": sum(1 for p in doc.pages if p.pdf_bg is not None),
        "strokes": sum(len(p.strokes) for p in doc.pages),
        "images": sum(len(p.images) for p in doc.pages),
        "size_mb": round(path.stat().st_size / (1024 * 1024), 2),
    }
