"""Bidirectional OneNote (.onenote.zip / OneNote Page XML / Windows .one) adapter using real ISF ink."""
from __future__ import annotations

import base64
import hashlib
import html
import io
import json
import math
import os
import re
import shutil
import subprocess
import tempfile
import zipfile
from contextlib import ExitStack
from pathlib import Path
from xml.etree import ElementTree as ET

from typing import List, Optional, Tuple

from ...ir import ImageElement, NoteDocument, NotePage, Stroke, StrokePoint
from . import isf

NS = "http://schemas.microsoft.com/office/onenote/2013/onenote"
MANIFEST = "inkbridge-onenote.json"
FORMAT = "inkbridge-onenote/1"
FILES = ("Import-OneNote.ps1", "Import.cmd", "README.txt")
ET.register_namespace("one", NS)


def _num(x):
    if not math.isfinite(x):
        raise ValueError("Non-finite OneNote geometry")
    return f"{x:.5f}".rstrip("0").rstrip(".") or "0"


def _child(parent, tag, **attrs):
    return ET.SubElement(parent, f"{{{NS}}}{tag}", attrs)


def _image(root, raw, fmt, x, y, w, h, z, background=False):
    if not (0 < w <= 1e6 and 0 < h <= 1e6):
        raise ValueError("Invalid OneNote image dimensions")
    image = _child(root, "Image", format=fmt, backgroundImage=str(background).lower())
    _child(image, "Position", x=_num(x), y=_num(y), z=str(z))
    _child(image, "Size", width=_num(w), height=_num(h))
    _child(image, "Data").text = base64.b64encode(raw).decode("ascii")


def _png(picture):
    dst = io.BytesIO()
    picture.save(dst, format="PNG")
    return dst.getvalue()


def _picture(item, scale):
    raw = item.data
    x, y, w, h = [v * scale for v in (item.x, item.y, item.w, item.h)]
    if not item.angle_rad:
        if raw.startswith(b"\x89PNG\r\n\x1a\n"):
            return raw, "png", x, y, w, h
        if raw.startswith(b"\xff\xd8"):
            return raw, "jpg", x, y, w, h
    from PIL import Image
    with Image.open(io.BytesIO(raw)) as source:
        picture = source.convert("RGBA")
    if item.angle_rad:
        # OneNote XML has no rotation property. Rotate only the image pixels.
        resolution = min(2, 4096 / max(w, h))
        picture = picture.resize((max(1, round(w * resolution)), max(1, round(h * resolution))))
        picture = picture.rotate(-math.degrees(item.angle_rad), expand=True,
                                 resample=Image.Resampling.BICUBIC)
        nw, nh = picture.width / resolution, picture.height / resolution
        x, y, w, h = x + (w - nw) / 2, y + (h - nh) / 2, nw, nh
    return _png(picture), "png", x, y, w, h


def _jpeg(picture, quality=88):
    dst = io.BytesIO()
    if picture.mode not in ("RGB", "L"):
        from PIL import Image
        bg = picture.convert("RGBA")
        canvas = Image.new("RGB", bg.size, (255, 255, 255))
        canvas.paste(bg, mask=bg.split()[-1])
        picture = canvas
    picture.save(dst, format="JPEG", quality=quality, optimize=True)
    return dst.getvalue()


def _pdf_image(pdf, index, w, h, *, smart_compress=False, pdf_scale=None, jpeg_quality=88):
    with ExitStack() as stack:
        page = pdf[index]
        stack.callback(page.close)
        pw, ph = page.get_size()
        zoom = min(w / pw, h / ph)
        max_zoom = pdf_scale if pdf_scale is not None else (2.0 if smart_compress else 2.5)
        bitmap = page.render(scale=zoom * min(max_zoom, 4096 / max(w, h)))
        stack.callback(bitmap.close)
        pil_img = bitmap.to_pil()
        png_bytes = _png(pil_img)
        if smart_compress:
            jpg_bytes = _jpeg(pil_img, quality=jpeg_quality)
            if len(jpg_bytes) < len(png_bytes) * 0.65:
                return jpg_bytes, "jpg", pw * zoom, ph * zoom
        return png_bytes, "png", pw * zoom, ph * zoom


def _page_scale(page):
    w, h = page.width, page.height
    if not (w > 0 and h > 0 and math.isfinite(w + h)):
        raise ValueError("Invalid page dimensions")
    return 595.28 / min(w, h), w, h


def _prepare_page_assets(doc, page, pdfs, stack, *, smart_compress=False, pdf_scale=None, jpeg_quality=88):
    scale, w, h = _page_scale(page)
    cw, ch = w * scale, h * scale
    bg_item = None
    bg_kind = "none"
    if page.pdf_bg:
        import pypdfium2 as pdfium
        bg = page.pdf_bg
        if bg.pdf_id not in pdfs:
            pdfs[bg.pdf_id] = pdfium.PdfDocument(doc.pdf_attachments[bg.pdf_id])
            stack.callback(pdfs[bg.pdf_id].close)
        raw, fmt, iw, ih = _pdf_image(
            pdfs[bg.pdf_id], bg.page_index, cw, ch,
            smart_compress=smart_compress, pdf_scale=pdf_scale, jpeg_quality=jpeg_quality,
        )
        bg_item = (raw, fmt, (cw - iw) / 2, (ch - ih) / 2, iw, ih)
        bg_kind = "pdf"
    elif page.bg_image:
        raw, fmt, *_ = _picture(page.bg_image, scale)
        bg_item = (raw, fmt, 0.0, 0.0, cw, ch)
        bg_kind = "image"
    float_items = []
    for item in sorted(page.images, key=lambda i: i.z_order):
        float_items.append(_picture(item, scale))
    stroke_xmin = stroke_ymin = 0.0
    ink_bytes = None
    if page.strokes:
        stroke_xmin = min(p.x for s in page.strokes for p in s.points)
        stroke_ymin = min(p.y for s in page.strokes for p in s.points)
        ink_bytes = isf.encode(page.strokes, scale, stroke_xmin, stroke_ymin)
    payload_bytes = (
        (len(bg_item[0]) if bg_item else 0)
        + sum(len(f[0]) for f in float_items)
        + (len(ink_bytes) if ink_bytes else 0)
    )
    return dict(
        page=page,
        scale=scale,
        cw=cw,
        ch=ch,
        bg_kind=bg_kind,
        bg_item=bg_item,
        float_items=float_items,
        stroke_xmin=stroke_xmin,
        stroke_ymin=stroke_ymin,
        ink_bytes=ink_bytes,
        payload_bytes=payload_bytes,
        strokes=len(page.strokes),
        points=sum(len(s.points) for s in page.strokes),
    )


def _build_sheet_xml(doc, prepared_pages, heading_text, *, page_gap=18.0):
    root = ET.Element(f"{{{NS}}}Page")
    first_page = prepared_pages[0]["page"]
    color = "#" + "".join(f"{max(0, min(255, round(c * 255))):02X}" for c in first_page.bg_rgb)
    _child(root, "PageSettings", color=color)
    heading = _child(root, "Title", showDate="false", showTime="false")
    _child(_child(heading, "OE"), "T").text = html.escape(heading_text)

    neg_xs = [item["stroke_xmin"] * item["scale"] for item in prepared_pages if item["ink_bytes"]]
    left = 36.0 - min(0.0, *neg_xs) if neg_xs else 36.0
    cur_y = 90.0
    if prepared_pages[0]["ink_bytes"]:
        cur_y -= min(0.0, prepared_pages[0]["stroke_ymin"] * prepared_pages[0]["scale"])

    z = 0
    ink_placements = []
    page_rects = []
    for idx, item in enumerate(prepared_pages):
        y0 = cur_y
        if idx > 0 and item["ink_bytes"] and item["stroke_ymin"] < 0:
            y0 -= item["stroke_ymin"] * item["scale"]
        page_rects.append(dict(
            source_page=item["page"].page_number,
            x=round(left, 5),
            y=round(y0, 5),
            w=round(item["cw"], 5),
            h=round(item["ch"], 5),
            bg_rgb=[round(float(c), 4) for c in item["page"].bg_rgb],
        ))
        if item["bg_item"]:
            raw, fmt, dx, dy, iw, ih = item["bg_item"]
            _image(root, raw, fmt, left + dx, y0 + dy, iw, ih, z, True)
            z += 1
        for raw, fmt, ix, iy, iw, ih in item["float_items"]:
            _image(root, raw, fmt, left + ix, y0 + iy, iw, ih, z, False)
            z += 1
        if item["ink_bytes"]:
            ink_placements.append((
                left + item["stroke_xmin"] * item["scale"],
                y0 + item["stroke_ymin"] * item["scale"],
                item["ink_bytes"],
            ))
        cur_y = y0 + item["ch"] + page_gap

    for ix, iy, ink_bytes in ink_placements:
        ink = _child(root, "InkDrawing", isUnclassified="true", inkOriginX="0", inkOriginY="0")
        _child(ink, "Position", x=_num(ix), y=_num(iy), z=str(z))
        _child(ink, "Data").text = base64.b64encode(ink_bytes).decode("ascii")
        z += 1

    return ET.tostring(root, encoding="utf-8"), page_rects


def _totals(rows):
    return dict(
        pages=sum(r.get("source_pages", 1) for r in rows),
        onenote_pages=len(rows),
        strokes=sum(r["strokes"] for r in rows),
        points=sum(r["points"] for r in rows),
        images=sum(r["images"] for r in rows),
        pdf_bg_pages=sum(
            r["pdf_bg_pages"] if "pdf_bg_pages" in r else int(r["background"] == "pdf")
            for r in rows
        ),
        bg_image_pages=sum(
            r["bg_image_pages"] if "bg_image_pages" in r else int(r["background"] == "image")
            for r in rows
        ),
    )


def _assets():
    for name in FILES:
        data = Path(__file__).with_name(name).read_bytes()
        yield name, data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")


def _make_section(kit, directory, output):
    """Only called on a newly generated private kit, never on a supplied ZIP."""
    with zipfile.ZipFile(kit) as z:
        z.extractall(directory)
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run(
        [str(powershell), "-NoProfile", "-STA", "-ExecutionPolicy", "RemoteSigned",
         "-File", str(directory / "Import-OneNote.ps1"), "-OutputPath", str(output)],
        capture_output=True, text=True, errors="replace",
    )
    if result.returncode or not output.is_file() or not output.stat().st_size:
        reason = (result.stderr or result.stdout).strip()[-1200:]
        raise RuntimeError(f"OneNote import failed. Check for a partial section before retrying. {reason}")


def write_onenote(doc, path, *, verify=True, layout="split", max_pages_per_sheet=50,
                  max_sheet_mb=25, page_gap=18.0, smart_compress=None, pdf_scale=None, jpeg_quality=88):
    if not doc.pages:
        raise ValueError("No matching pages to export")
    if layout not in ("split", "single"):
        raise ValueError(f"Unsupported OneNote layout: {layout!r} (expected 'single' or 'split')")
    if smart_compress is None:
        smart_compress = (layout == "single")
    native = path.suffix.lower() == ".one"
    if native and os.name != "nt":
        raise ValueError("Direct .one output requires Windows desktop OneNote. Use .onenote.zip here.")
    if not native and path.suffix.lower() != ".zip":
        raise ValueError("Use .onenote.zip for the import kit. Windows OneNote creates the .one file.")
    if path.exists():
        raise FileExistsError(f"Refusing to replace an existing file: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    if any(p.pdf_bg for p in doc.pages):
        doc.warnings.append("OneNote PDF backgrounds are rasterized. Ink stays separate.")
    if any(not p.strokes for p in doc.pages):
        doc.warnings.append("Some pages have no decoded handwriting. Check the per-page stroke counts.")
    if any(i.angle_rad for p in doc.pages for i in p.images):
        doc.warnings.append("Image rotation is baked into individual PNGs.")
    clean_title = re.sub(r"[\x00-\x1f\ufffe\uffff]", " ", doc.title).strip() or "InkBridge"
    rows = []
    max_sheet_bytes = max(1, int(max_sheet_mb * 1024 * 1024))
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".inkbridge-") as work:
        tmp = Path(work) / "export.zip"
        try:
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z, ExitStack() as stack:
                pdfs = {}
                for name, data in _assets():
                    z.writestr(name, data)

                def _emit_sheet(sheet_idx, chunk, total_chunks=None):
                    p_first = chunk[0]["page"].page_number
                    p_last = chunk[-1]["page"].page_number
                    if layout == "split":
                        heading_text = f"{clean_title} · {p_first}"
                        src_label = p_first
                    elif total_chunks == 1:
                        heading_text = clean_title
                        src_label = p_first if len(chunk) == 1 else f"{p_first}-{p_last}"
                    else:
                        heading_text = f"{clean_title} · {p_first}-{p_last}"
                        src_label = p_first if len(chunk) == 1 else f"{p_first}-{p_last}"
                    data, page_rects = _build_sheet_xml(doc, chunk, heading_text, page_gap=page_gap)
                    name = f"pages/{sheet_idx:06d}.xml"
                    z.writestr(name, data)
                    pdf_cnt = sum(1 for c in chunk if c["bg_kind"] == "pdf")
                    bgi_cnt = sum(1 for c in chunk if c["bg_kind"] == "image")
                    bg_cnt = pdf_cnt + bgi_cnt
                    bg_kind = "pdf" if pdf_cnt else "image" if bgi_cnt else "none"
                    row = dict(
                        file=name,
                        sha256=hashlib.sha256(data).hexdigest(),
                        source_page=src_label,
                        strokes=sum(c["strokes"] for c in chunk),
                        points=sum(c["points"] for c in chunk),
                        images=sum(len(c["float_items"]) for c in chunk),
                        background=bg_kind,
                        page_rects=page_rects,
                    )
                    if layout == "single":
                        row["backgrounds"] = bg_cnt
                        row["source_pages"] = len(chunk)
                        row["pdf_bg_pages"] = pdf_cnt
                        row["bg_image_pages"] = bgi_cnt
                    rows.append(row)

                if layout == "split":
                    for i, p in enumerate(doc.pages, 1):
                        prep = _prepare_page_assets(doc, p, pdfs, stack, smart_compress=smart_compress,
                                                    pdf_scale=pdf_scale, jpeg_quality=jpeg_quality)
                        _emit_sheet(i, [prep])
                else:
                    # Stream into chunks bounded by max_pages_per_sheet and max_sheet_bytes
                    # so huge 500+ page textbooks stay safely below OneNote COM/sync limits
                    # while normal notebooks stay on 1 single continuous OneNote page.
                    sheet_idx = 0
                    chunk = []
                    chunk_bytes = 0
                    emitted_any = False
                    for p in doc.pages:
                        prep = _prepare_page_assets(doc, p, pdfs, stack, smart_compress=smart_compress,
                                                    pdf_scale=pdf_scale, jpeg_quality=jpeg_quality)
                        if chunk and (
                            len(chunk) >= max_pages_per_sheet
                            or chunk_bytes + prep["payload_bytes"] > max_sheet_bytes
                        ):
                            sheet_idx += 1
                            _emit_sheet(sheet_idx, chunk, total_chunks=2)
                            emitted_any = True
                            chunk = []
                            chunk_bytes = 0
                        chunk.append(prep)
                        chunk_bytes += prep["payload_bytes"]
                    if chunk:
                        sheet_idx += 1
                        _emit_sheet(sheet_idx, chunk, total_chunks=2 if emitted_any else 1)

                z.writestr(MANIFEST, json.dumps(dict(format=FORMAT, title=doc.title, layout=layout,
                                                    pages=rows, warnings=doc.warnings),
                                                ensure_ascii=False, indent=2))
        except ImportError as exc:
            raise RuntimeError("Install inkbridge[onenote] for PDF or non-standard image support") from exc
        check = verify_onenote(tmp) if verify or native else None
        if native:
            _make_section(tmp, Path(work), path)
            check.update(scope="onenote-readback", needs_windows_import=False)
        else:
            # Exclusive creation protects parallel runs even on exFAT.
            with tmp.open("rb") as src, path.open("xb") as dst:
                try:
                    shutil.copyfileobj(src, dst)
                    dst.flush()
                    os.fsync(dst.fileno())
                except Exception:
                    dst.close()
                    path.unlink(missing_ok=True)
                    raise
    return dict(**_totals(rows), layout=layout, output_bytes=path.stat().st_size,
                needs_windows_import=not native, package_check=check)


def _check_page(raw, row):
    if hashlib.sha256(raw).hexdigest() != row["sha256"]:
        raise ValueError("OneNote page digest mismatch")
    if b"<!DOCTYPE" in raw:
        raise ValueError("Unexpected DTD in OneNote page")
    root = ET.fromstring(raw)
    one = "{" + NS + "}"
    if root.tag != one + "Page" or root.get("ID") is not None or root.find(one + "Title") is None:
        raise ValueError("Invalid OneNote page template")
    counts = dict(strokes=0, points=0, images=0, background=0)
    for item in root:
        if item.tag in (one + "PageSettings", one + "Title"):
            continue
        if item.find(one + "Position") is None:
            raise ValueError("Missing OneNote object position")
        data = base64.b64decode(item.findtext(one + "Data") or "", validate=True)
        if item.tag == one + "InkDrawing":
            for _, xs, _, _ in isf.decode(data):
                counts["strokes"] += 1
                counts["points"] += len(xs)
        elif item.tag == one + "Image":
            fmt = item.get("format")
            if item.find(one + "Size") is None or not (
                (fmt == "png" and data.startswith(b"\x89PNG\r\n\x1a\n")) or
                (fmt == "jpg" and data.startswith(b"\xff\xd8"))
            ):
                raise ValueError("Invalid OneNote image")
            counts["background" if item.get("backgroundImage") == "true" else "images"] += 1
        else:
            raise ValueError("Unexpected OneNote page object")
    bg_expected = row["backgrounds"] if "backgrounds" in row else int(row["background"] != "none")
    if row["background"] not in ("none", "pdf", "image") or counts.pop("background") != bg_expected:
        raise ValueError("OneNote background mismatch")
    if any(row[k] != v for k, v in counts.items()):
        raise ValueError("OneNote stroke/point/image count mismatch")


def _parse_hex_rgb(color_str: Optional[str]) -> Tuple[float, float, float]:
    if not color_str:
        return (1.0, 1.0, 1.0)
    s = color_str.strip().lstrip("#")
    if len(s) == 6:
        try:
            return (int(s[0:2], 16) / 255.0, int(s[2:4], 16) / 255.0, int(s[4:6], 16) / 255.0)
        except ValueError:
            pass
    return (1.0, 1.0, 1.0)


def _decode_isf_strokes(ink_bytes: bytes, ox: float, oy: float) -> List[Stroke]:
    strokes: List[Stroke] = []
    for style, xs, ys, ps in isf.decode(ink_bytes):
        c = style[isf.COLOR]
        r = (c & 0xFF) / 255.0
        g = ((c >> 8) & 0xFF) / 255.0
        b = ((c >> 16) & 0xFF) / 255.0
        transp = style.get(isf.TRANSPARENCY, 0)
        a = max(0.0, min(1.0, (255 - transp) / 255.0))
        if style.get(isf.ROP) == 9:
            pen_type = "highlighter"
        elif (style.get(isf.FLAGS, 16) & 4) == 0:
            pen_type = "fountain"
        else:
            pen_type = "ballpoint"
        width_pt = max(0.25, style[isf.WIDTH] / isf.HIMETRIC_PER_PT)
        pts = [
            StrokePoint(
                x=ox + hx / isf.HIMETRIC_PER_PT,
                y=oy + hy / isf.HIMETRIC_PER_PT,
                pressure=max(0.05, min(1.5, hp / 1023.0)),
            )
            for hx, hy, hp in zip(xs, ys, ps)
        ]
        if pts:
            strokes.append(Stroke(points=pts, width=width_pt, rgba=(r, g, b, a), pen_type=pen_type))
    return strokes


def _parse_sheet_xml(raw: bytes, page_rects: Optional[List[dict]], *, include_images: bool,
                     start_page_num: int) -> Tuple[str, List[NotePage]]:
    if b"<!DOCTYPE" in raw:
        raise ValueError("Unexpected DTD in OneNote page XML")
    root = ET.fromstring(raw)
    one = "{" + NS + "}"
    if root.tag != one + "Page":
        raise ValueError(f"Expected OneNote <Page> root element, got {root.tag}")

    ps = root.find(one + "PageSettings")
    sheet_bg_rgb = _parse_hex_rgb(ps.get("color") if ps is not None else None)
    title_el = root.find(f"{one}Title/{one}OE/{one}T")
    sheet_title = html.unescape(title_el.text or "").strip() if title_el is not None else ""

    bg_images = []
    float_images = []
    ink_blocks = []
    img_counter = 0

    for item in root:
        if item.tag in (one + "PageSettings", one + "Title"):
            continue
        pos = item.find(one + "Position")
        if pos is None:
            continue
        px = float(pos.get("x", "0"))
        py = float(pos.get("y", "0"))
        pz = int(float(pos.get("z", "0")))
        data_text = item.findtext(one + "Data") or ""
        if not data_text.strip():
            continue
        raw_bytes = base64.b64decode(data_text, validate=True)

        if item.tag == one + "Image":
            sz = item.find(one + "Size")
            if sz is None:
                continue
            pw = float(sz.get("width", "0"))
            ph = float(sz.get("height", "0"))
            fmt = (item.get("format") or "png").lower()
            ext = "jpg" if fmt in ("jpg", "jpeg") else "png"
            img_counter += 1
            entry = (px, py, pw, ph, pz, f"onenote_img_{img_counter}.{ext}", raw_bytes)
            if item.get("backgroundImage") == "true":
                bg_images.append(entry)
            else:
                float_images.append(entry)
        elif item.tag == one + "InkDrawing":
            strokes = _decode_isf_strokes(raw_bytes, px, py)
            if strokes:
                ink_blocks.append((px, py, strokes))

    # Build canonical page frames
    frames: List[dict] = []
    if page_rects:
        for pr in page_rects:
            frames.append(dict(
                x=float(pr["x"]),
                y=float(pr["y"]),
                w=float(pr["w"]),
                h=float(pr["h"]),
                bg_rgb=tuple(pr.get("bg_rgb", sheet_bg_rgb)),
            ))
    elif bg_images:
        for bx, by, bw, bh, *_ in sorted(bg_images, key=lambda b: b[1]):
            frames.append(dict(x=bx, y=by, w=bw, h=bh, bg_rgb=sheet_bg_rgb))
    else:
        # Infer single-page canvas from content bounds (default A4 portrait 595.28 x 841.89)
        all_xs = [36.0]
        all_ys = [90.0]
        max_x = 36.0 + 595.28
        max_y = 90.0 + 841.89
        for ix, iy, iw, ih, *_ in float_images:
            all_xs.append(ix)
            all_ys.append(iy)
            max_x = max(max_x, ix + iw)
            max_y = max(max_y, iy + ih)
        for _, _, strokes in ink_blocks:
            for s in strokes:
                for pt in s.points:
                    all_xs.append(pt.x)
                    all_ys.append(pt.y)
                    max_x = max(max_x, pt.x + 20.0)
                    max_y = max(max_y, pt.y + 20.0)
        ox = min(36.0, min(all_xs))
        oy = min(90.0, min(all_ys))
        frames.append(dict(x=ox, y=oy, w=max(595.28, max_x - ox), h=max(841.89, max_y - oy), bg_rgb=sheet_bg_rgb))

    def _assign_frame(cy: float) -> int:
        if len(frames) == 1:
            return 0
        for idx, fr in enumerate(frames):
            if fr["y"] - 4.0 <= cy <= fr["y"] + fr["h"] + 4.0:
                return idx
        # Nearest vertical center
        return min(range(len(frames)), key=lambda i: abs(cy - (frames[i]["y"] + frames[i]["h"] / 2.0)))

    pages: List[NotePage] = [
        NotePage(
            page_number=start_page_num + i,
            width=fr["w"],
            height=fr["h"],
            bg_rgb=fr["bg_rgb"],
        )
        for i, fr in enumerate(frames)
    ]

    if include_images:
        for bx, by, bw, bh, bz, fname, rbytes in bg_images:
            fi = _assign_frame(by + bh / 2.0)
            fr = frames[fi]
            pages[fi].bg_image = ImageElement(
                filename=fname,
                data=rbytes,
                x=bx - fr["x"],
                y=by - fr["y"],
                w=bw,
                h=bh,
                z_order=bz,
            )
        for ix, iy, iw, ih, iz, fname, rbytes in float_images:
            fi = _assign_frame(iy + ih / 2.0)
            fr = frames[fi]
            pages[fi].images.append(ImageElement(
                filename=fname,
                data=rbytes,
                x=ix - fr["x"],
                y=iy - fr["y"],
                w=iw,
                h=ih,
                z_order=iz,
            ))

    for _, _, strokes in ink_blocks:
        for s in strokes:
            cy = sum(pt.y for pt in s.points) / len(s.points)
            fi = _assign_frame(cy)
            fr = frames[fi]
            shifted = [
                StrokePoint(x=pt.x - fr["x"], y=pt.y - fr["y"], pressure=pt.pressure)
                for pt in s.points
            ]
            pages[fi].strokes.append(Stroke(
                points=shifted,
                width=s.width,
                rgba=s.rgba,
                pen_type=s.pen_type,
                created_ms=s.created_ms,
            ))

    return sheet_title, pages


def read_onenote(
    path: Path,
    *,
    page_filter=None,
    include_images: bool = True,
) -> NoteDocument:
    """Read a OneNote .onenote.zip kit or standalone OneNote Page XML into NoteDocument."""
    path = Path(path)
    all_pages: List[NotePage] = []
    warnings: List[str] = []
    title = path.stem

    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path, "r") as z:
            manifest = json.loads(z.read(MANIFEST))
            if manifest.get("format") != FORMAT:
                raise ValueError(f"Unsupported OneNote kit format: {manifest.get('format')!r}")
            title = str(manifest.get("title") or title)
            for row in manifest.get("pages", []):
                raw = z.read(row["file"])
                _, sheet_pages = _parse_sheet_xml(
                    raw,
                    row.get("page_rects"),
                    include_images=include_images,
                    start_page_num=len(all_pages) + 1,
                )
                all_pages.extend(sheet_pages)
    else:
        raw = path.read_bytes()
        sheet_title, sheet_pages = _parse_sheet_xml(
            raw,
            None,
            include_images=include_images,
            start_page_num=1,
        )
        if sheet_title:
            title = sheet_title
        all_pages.extend(sheet_pages)

    if page_filter is not None:
        wanted = set(page_filter)
        all_pages = [p for p in all_pages if p.page_number in wanted]
        for idx, p in enumerate(all_pages, 1):
            p.page_number = idx

    return NoteDocument(
        title=title,
        pages=all_pages,
        source_format="onenote",
        warnings=warnings,
    )


def verify_onenote(path):
    with zipfile.ZipFile(path) as z:
        manifest = json.loads(z.read(MANIFEST))
        rows = manifest["pages"]
        if manifest["format"] != FORMAT or not rows or len(z.namelist()) != len(rows) + len(FILES) + 1:
            raise ValueError("Invalid OneNote import kit")
        for name, data in _assets():
            if z.read(name) != data:
                raise ValueError(f"Unrecognized OneNote importer resource: {name}")
        for i, row in enumerate(rows, 1):
            if row["file"] != f"pages/{i:06d}.xml":
                raise ValueError("Unexpected OneNote page order")
            _check_page(z.read(row["file"]), row)
    return dict(ok=True, format="onenote", scope="package", needs_windows_import=True,
                title=manifest["title"], warnings=manifest["warnings"], **_totals(rows))
