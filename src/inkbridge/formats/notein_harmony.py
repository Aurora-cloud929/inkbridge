"""Write editable notebooks for HarmonyOS Notein content database v27."""

from __future__ import annotations

import copy
from contextlib import closing
from decimal import Decimal
import gzip
import html
import json
import math
import re
import sqlite3
import struct
from tempfile import TemporaryDirectory
import time
import uuid
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ..ir import NoteDocument, Stroke
from ..pdf_utils import detect_image_ext, impose_pdf_pages
from .notein_harmony_schema import SCHEMA

NOTEIN_LONG_EDGE = 1754.0
THEME_PREFIX = "com.orion.notein.domain.models.papertheme"


def float32(value):
    """Round geometry to the same precision as Notein's native input samples."""
    return struct.unpack('>f', struct.pack('>f', value))[0]


def native_json(value):
    """Match the template's compact JSON, with an exponent for every floating value."""
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError('Non-finite ink input')
        if value == 0:
            return '0E0'
        mantissa, exponent = format(Decimal(repr(value)).normalize(), 'E').split('E')
        return f'{mantissa}E{int(exponent)}'
    if isinstance(value, list):
        return '[' + ','.join(map(native_json, value)) + ']'
    if isinstance(value, dict):
        return '{' + ','.join(json.dumps(k) + ':' + native_json(v) for k, v in value.items()) + '}'
    return json.dumps(value, ensure_ascii=False)


def insert_row(db, table, row):
    """Copy native rows while keeping the exact set of columns from this app version."""
    fields = ','.join(row)
    markers = ','.join('?' for _ in row)
    db.execute(f'INSERT INTO {table} ({fields}) VALUES ({markers})', tuple(row.values()))


def to_signed_argb(argb):
    """Convert unsigned ARGB to SQLite signed int32."""
    return argb - (1 << 32) if argb >= (1 << 31) else argb


def bounds_of_xy(xy_list, width):
    """Compute a float32 bounding box around a stroked path."""
    half = width / 2.0
    xs = [p['x'] for p in xy_list]
    ys = [p['y'] for p in xy_list]
    return {
        'left': float32(min(xs) - half),
        'top': float32(min(ys) - half),
        'right': float32(max(xs) + half),
        'bottom': float32(max(ys) + half),
    }


def split_xy_monotonic(pts):
    """Split at axis reversals, sharing each turning point between adjacent segments."""
    if len(pts) < 2:
        return []
    segments = []
    cur = [pts[0]]
    sx = sy = 0
    for pt in pts[1:]:
        prev = cur[-1]
        dx = pt[0] - prev[0]
        dy = pt[1] - prev[1]
        nsx = 1 if dx > 0 else (-1 if dx < 0 else 0)
        nsy = 1 if dy > 0 else (-1 if dy < 0 else 0)
        if (sx * nsx < 0) or (sy * nsy < 0):
            segments.append(cur)
            cur = [prev, pt]
            sx, sy = nsx, nsy
        else:
            cur.append(pt)
            if nsx != 0:
                sx = nsx
            if nsy != 0:
                sy = nsy
    if len(cur) >= 2:
        segments.append(cur)
    return segments

def new_id():
    return str(uuid.uuid4())


def blank_theme(rgb, orientation, width, height):
    """Wrap a solid-color background in Notein's blank-paper theme."""
    return native_json(dict(
        type=f'{THEME_PREFIX}.LambdaPaperTheme', name='basic_theme_blank',
        orientation=orientation,
        baseTheme=dict(type=f'{THEME_PREFIX}.ColorPaperTheme', color=rgba_to_u32_argb((*rgb, 1.0))),
        category=dict(id=4097, name='basic_category'),
        paperStyle=dict(type=f'{THEME_PREFIX}.paperstyle.BlankPaperStyle',
                        paperWidth=width, paperHeight=height,
                        leftPadding=0.0, topPadding=0.0, rightPadding=0.0, bottomPadding=0.0,
                        foregroundAlpha=0.0, requiredItemSpace=0.0, horizontalFlip=False),
    ))


def rgba_to_u32_argb(rgba: Tuple[float, float, float, float]) -> int:
    """Encode an RGBA color as unsigned ARGB."""
    r = max(0, min(255, round(rgba[0] * 255)))
    g = max(0, min(255, round(rgba[1] * 255)))
    b = max(0, min(255, round(rgba[2] * 255)))
    a = max(0, min(255, round(rgba[3] * 255)))
    return (a << 24) | (r << 16) | (g << 8) | b


def simplify_ir_points(pts, scale: float, min_dist: float):
    """Quantize points before applying the minimum spacing constraint."""
    if not pts:
        return []
    out = [(float32(pts[0].x * scale), float32(pts[0].y * scale), 0, float(pts[0].pressure))]
    for idx, pt in enumerate(pts[1:], 1):
        sx = float32(pt.x * scale)
        sy = float32(pt.y * scale)
        if math.hypot(sx - out[-1][0], sy - out[-1][1]) >= min_dist:
            out.append((sx, sy, idx * 8, float(pt.pressure)))
    return out


def convert_ir_stroke(
    base_stroke: dict,
    stroke: Stroke,
    scale: float,
    min_dist: float,
    ballpoint_width: float,
    t_counter: int,
    t_base: int,
) -> Tuple[List[dict], List[dict], int]:
    """Encode a stroke as editable ballpoint segments or highlight shapes."""
    color_u32 = rgba_to_u32_argb(stroke.rgba)
    if stroke.pen_type == 'highlighter' or stroke.rgba[3] < 0.75:
        sh_w = float32(max(4.0, stroke.width * scale / 0.72))
        kept = simplify_ir_points(stroke.points, scale, max(2.0, min_dist))
        signed_color = to_signed_argb(color_u32)
        shapes = []
        for a, b_pt in zip(kept, kept[1:]):
            xy = [{'x': a[0], 'y': a[1]}, {'x': b_pt[0], 'y': b_pt[1]}]
            b = bounds_of_xy(xy, sh_w)
            shapes.append({
                'color': signed_color,
                'width': sh_w,
                'points': native_json(xy),
                'type': 7,
                'blend_mode': 0,
                'layer_id': 'default',
                'tape_like': 0,
                'style': 0,
                'opacity_of_fill_color': 0,
                'creation_time': t_base + t_counter * 10,
                'left': b['left'],
                'top': b['top'],
                'right': b['right'],
                'bottom': b['bottom'],
                'corner_radius': 0.0,
                'selection_rotation': 0.0,
            })
            t_counter += 1
        return [], shapes, t_counter

    w = float32(ballpoint_width)
    eff_dist = max(min_dist, w + 0.05)
    kept = simplify_ir_points(stroke.points, scale, eff_dist)
    if len(kept) < 2:
        return [], [], t_counter

    segs = split_xy_monotonic(kept)
    recs = []
    for seg in segs:
        if len(seg) < 2:
            continue
        t0 = seg[0][2]
        inputs = []
        prev_t = -1.0
        for x, y, t, p in seg:
            sec = max(prev_t + 0.004, (t - t0) / 1000.0) if prev_t >= 0 else 0.0
            inputs.append({
                'x': x,
                'y': y,
                'elapsedSeconds': sec,
                'pressure': max(0.01, min(1.0, p)),
            })
            prev_t = sec
        rec = copy.deepcopy(base_stroke)
        rec['color'] = color_u32
        rec['width'] = w
        rec['creationTime'] = t_base + t_counter * 10
        rec['ink']['seed'] = 0
        rec['ink']['inputs'] = inputs
        rec['bounds'] = bounds_of_xy(inputs, w)
        recs.append(rec)
        t_counter += 1
    return recs, [], t_counter


def extract_hinote_textboxes(hinote_path: Path) -> Dict[int, List[dict]]:
    """Read live Huawei textboxes and apply each element's center-based scale."""
    by_page: Dict[int, List[dict]] = {}
    with zipfile.ZipFile(hinote_path) as archive:
        for name in archive.namelist():
            if not (name.startswith('pages/') and name.endswith('.jhinote')):
                continue
            obj = json.loads(gzip.decompress(archive.read(name))).get('customNotePageContent') or {}
            if obj.get('isDelete'):
                continue
            pnum = int(obj.get('pageNumber') or 0)
            for el in obj.get('pageElement') or []:
                if el.get('isDelete') or el.get('elementType') != 0:
                    continue
                txt = el.get('contentText') or ''
                if not txt:
                    continue
                px = float(el.get('positionX', 0.0))
                py = float(el.get('positionY', 0.0))
                w = float(el.get('width', 0.0))
                h = float(el.get('height', 0.0))
                sc = float(el.get('scale', 1.0) or 1.0)
                cx, cy = px + w / 2.0, py + h / 2.0
                sw, sh = w * sc, h * sc
                ht = el.get('html') or ''
                cm = re.search(r'color\s*=\s*"#([0-9a-fA-F]{6,8})"', ht)
                if cm:
                    hex_c = cm.group(1)
                    if len(hex_c) == 6:
                        hex_c = 'ff' + hex_c
                    color_u32 = int(hex_c, 16)
                    color_hex = '#' + hex_c.lower()
                else:
                    color_u32 = 4278190080
                    color_hex = '#ff000000'
                by_page.setdefault(pnum, []).append({
                    'text': txt,
                    'x0': cx - sw / 2.0,
                    'y0': cy - sh / 2.0,
                    'x1': cx + sw / 2.0,
                    'y1': cy + sh / 2.0,
                    'scale': sc,
                    'color_u32': color_u32,
                    'color_hex': color_hex,
                })
    return by_page


def write_harmony_notein(
    doc: NoteDocument,
    out_path: Path,
    *,
    min_dist: float = 4.0,
    ballpoint_width: float = 1.45,
    include_pdf: bool = True,
    include_images: bool = True,
    include_textboxes: bool = True,
    textboxes_by_page: Optional[Dict[int, List[dict]]] = None,
    page_ink: Optional[Dict[int, Tuple[float, float]]] = None,
) -> dict:
    """Export an IR document as a standalone HarmonyOS Notein archive."""
    if not doc.pages:
        raise ValueError("No pages to export")
    page_ink = page_ink or {}
    if set(page_ink).difference(page.page_number for page in doc.pages):
        raise ValueError("Ink overrides must refer to source pages included in the export")
    ink_settings = [(min_dist, ballpoint_width), *page_ink.values()]
    if not all(math.isfinite(value) and value > 0 for pair in ink_settings for value in pair):
        raise ValueError("Minimum point spacing and pen width must be positive finite values")
    if out_path.suffix.lower() != ".notein":
        raise ValueError("HarmonyOS Notein output must use the .notein extension")

    db = sqlite3.connect(":memory:")
    db.executescript(SCHEMA)
    t_base = int(time.time() * 1000)
    note_id = new_id()
    page_ids = [new_id() for _ in doc.pages]
    textboxes_by_page = textboxes_by_page or {}
    insert_row(db, 'NoteContentEntity', dict(
        id=note_id, page_list=native_json(page_ids), page_layer_list='["default"]',
        outline_list='[]', default_page_id='', pdf_info_id='', saved_page_index=0,
        activated_page_layer_id='', zoom=1.0, unbounded_page_offset_x=0.0,
        unbounded_page_offset_y=0.0, unbounded_note=0, creation_time=t_base,
        last_modification_time=t_base,
    ))
    insert_row(db, 'PageLayerEntity', dict(id='default', note_id=note_id, visible=1))
    base_stroke = dict(
        type=1, points=[], bounds={}, layerId='default',
        ink=dict(version=1, recipeVersion=1, recipeId='harmony-ballpoint-solid-v1',
                 seed=0, pressureMode='none', transform=[1.0, 0.0, 0.0, 1.0, 0.0, 0.0]),
    )

    zip_extra: Dict[str, bytes] = {}
    pdf_groups: Dict[str, List[Tuple[int, float, float, Tuple[float, float, float]]]] = {}
    pdf_meta: Dict[str, Tuple[str, str]] = {}
    page_pdf_map: Dict[int, Tuple[str, str, int]] = {}

    if include_pdf:
        for p_idx, page in enumerate(doc.pages):
            if page.pdf_bg and page.pdf_bg.pdf_id in doc.pdf_attachments:
                src_pid = page.pdf_bg.pdf_id
                if src_pid not in pdf_meta:
                    info_id = new_id()
                    pdf_fname = f'{new_id()}.pdf'
                    pdf_meta[src_pid] = (info_id, pdf_fname)
                    pdf_groups[src_pid] = []
                info_id, pdf_fname = pdf_meta[src_pid]
                long_pt = 841.91
                s_pt = long_pt / max(page.width, page.height, 1.0)
                out_idx = len(pdf_groups[src_pid])
                pdf_groups[src_pid].append((page.pdf_bg.page_index, page.width * s_pt, page.height * s_pt, page.bg_rgb))
                page_pdf_map[p_idx] = (info_id, pdf_fname, out_idx)

        for src_pid, specs in pdf_groups.items():
            info_id, pdf_fname = pdf_meta[src_pid]
            imposed = impose_pdf_pages(doc.pdf_attachments[src_pid], specs)
            zip_extra[f'note_local_uri_theme_{pdf_fname}'] = imposed
            insert_row(db, 'PdfInfoEntity', {
                'id': info_id,
                'pdf_path': f'/data/storage/el2/base/files/documents/{pdf_fname}',
                'tn_path': '',
                'password': None,
            })

    total_strokes = 0
    total_shapes = 0
    total_images = 0
    total_textboxes = 0
    pdf_bg_pages = 0

    for p_idx, (pid, page) in enumerate(zip(page_ids, doc.pages)):
        is_land = page.width >= page.height
        ori = 'HORIZONTAL' if is_land else 'VERTICAL'
        scale = NOTEIN_LONG_EDGE / max(page.width, page.height, 1.0)
        cw = page.width * scale
        ch = page.height * scale
        spec_w = round(min(cw, ch))
        spec_h = round(max(cw, ch))

        page_row = dict(
            id=pid, note_id=note_id, tn_path='', page_orientation=ori,
            paper_spec=native_json(dict(name='Custom', info='', width=spec_w, height=spec_h)),
            paper_theme=blank_theme(page.bg_rgb, ori, cw, ch),
            paper_padding='{"left":0,"top":0,"right":0,"bottom":0}', padding_color=-1,
            creation_time=t_base, last_modification_time=t_base, unbounded=0, source=int(p_idx > 0),
            recover_note_id='', recover_note_title='', recover_index=-1, is_in_trash_bin=0,
        )
        if p_idx in page_pdf_map:
            info_id, pdf_fname, pdf_pg_idx = page_pdf_map[p_idx]
            page_row['paper_spec'] = json.dumps({
                'name': 'PDF', 'info': '', 'width': spec_w, 'height': spec_h,
            }, ensure_ascii=False)
            page_row['paper_theme'] = json.dumps({
                'type': 'com.orion.notein.domain.models.papertheme.PdfPaperTheme',
                'name': '',
                'orientation': ori,
                'pageNum': pdf_pg_idx,
                'pdfInfo': {
                    'id': info_id,
                    'pdfPath': f'/data/storage/el2/base/files/documents/{pdf_fname}',
                    'tnPath': '',
                },
            }, ensure_ascii=False)
            pdf_bg_pages += 1
        insert_row(db, 'PageEntity', page_row)

        if include_images:
            for img_idx, img in enumerate(page.images):
                img_id = new_id()
                ext = detect_image_ext(img.data)
                img_fname = f'{img_id}{ext}'
                zip_extra[f'note_image_{img_fname}'] = img.data
                left = float32(img.x * scale)
                top = float32(img.y * scale)
                right = float32((img.x + img.w) * scale)
                bottom = float32((img.y + img.h) * scale)
                insert_row(db, 'ImageEntity', {
                    'id': img_id,
                    'uri': f'/data/storage/el2/base/files/images/{note_id}/{img_fname}',
                    'layer': img_idx,
                    'layer_id': 'default',
                    'bounds': native_json({'left': left, 'top': top, 'right': right, 'bottom': bottom}),
                    'rotation': float(math.degrees(img.angle_rad)),
                    'page_id': pid,
                    'creation_time': t_base + img_idx * 10,
                    'last_modification_time': t_base + img_idx * 10,
                    'left': left,
                    'top': top,
                    'right': right,
                    'bottom': bottom,
                    'fixed': 0,
                })
                total_images += 1

        if include_textboxes:
            for tb_idx, tb in enumerate(textboxes_by_page.get(page.page_number, [])):
                tb_id = new_id()
                left = float32(tb['x0'] * cw)
                top = float32(tb['y0'] * ch)
                right = float32(tb['x1'] * cw)
                bottom = float32(tb['y1'] * ch)
                box_w = float32(max(40.0, right - left))
                box_h = float32(max(30.0, bottom - top))
                font_px = max(12, min(28, round(30.0 * tb['scale'])))
                esc_txt = html.escape(tb['text'], quote=False)
                tb_html = (
                    f'<div align="left"><font style="font-size:{font_px}px">'
                    f'<font style="color: {tb["color_hex"]}">{esc_txt}</font></font></div>'
                )
                insert_row(db, 'TextBoxEntity', {
                    'id': tb_id,
                    'page_id': pid,
                    'text': tb_html,
                    'text_size': 0.0,
                    'box_width': box_w,
                    'box_height': box_h,
                    'line_height': 0.0,
                    'background_color': 0,
                    'bounds': native_json({'left': left, 'top': top, 'right': right, 'bottom': bottom}),
                    'layer': 0,
                    'layer_id': 'default',
                    'default_text_color': tb['color_u32'],
                    'creation_time': t_base + tb_idx * 10,
                    'left': left,
                    'top': top,
                    'right': right,
                    'bottom': bottom,
                    'local_transform_json': None,
                })
                total_textboxes += 1

        t_counter = 0
        spacing, width = page_ink.get(page.page_number, (min_dist, ballpoint_width))
        for st in page.strokes:
            srecs, shrows, t_counter = convert_ir_stroke(
                base_stroke, st, scale, spacing, width, t_counter, t_base
            )
            for rec in srecs:
                obj = copy.deepcopy(rec)
                obj['id'] = new_id()
                row = {}
                row.update(
                    id=obj['id'],
                    page_id=pid,
                    layer_id=obj['layerId'],
                    creation_time=obj['creationTime'],
                    record_json=native_json(obj),
                    **obj['bounds'],
                )
                insert_row(db, 'StrokeEntity', row)
                total_strokes += 1
            for srow in shrows:
                insert_row(db, 'ShapeEntity', dict(srow, id=new_id(), page_id=pid))
                total_shapes += 1

    db.commit()
    meta = dict(
        id=note_id,
        title=doc.title or out_path.stem,
        totalPagesCount=len(page_ids),
        tnPath='', tnWidth=0, tnHeight=0, userId='', favorite=False, inTrashBin=False,
        creationTime=t_base, lastModificationTime=t_base, lastOpenedTime=t_base,
        sortKey=0, unboundedNote=False, lockAdded=False, labelId=0,
    )
    # Backup works on the project's supported Python versions, including 3.9.
    with closing(db), TemporaryDirectory() as directory:
        database_path = Path(directory) / 'content.db'
        with closing(sqlite3.connect(database_path)) as target:
            db.backup(target)
        with zipfile.ZipFile(out_path, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('note_meta.json', json.dumps(meta, ensure_ascii=False))
            archive.writestr('note_extra.json', '{"dbVersion":12,"contentDBVersion":27}')
            archive.write(database_path, f'note_database_note_{note_id}_db')
            for name, blob in zip_extra.items():
                archive.writestr(name, blob)

    return {
        'ok': True,
        'format': 'notein-harmony',
        'pages': len(doc.pages),
        'pdf_bg_pages': pdf_bg_pages,
        'strokes': total_strokes,
        'shapes': total_shapes,
        'images': total_images,
        'textboxes': total_textboxes,
        'output_bytes': out_path.stat().st_size,
    }
