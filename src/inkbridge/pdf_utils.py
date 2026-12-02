"""
Lossless PDF & image inspection/imposition utilities for InkBridge.
"""

from __future__ import annotations

import io
import math
import struct
from typing import List, Optional, Sequence, Tuple

try:
    import pypdf as _pypdf
except ImportError:
    _pypdf = None


def pdf_num(v: float) -> str:
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def image_dimensions(data: bytes) -> Optional[Tuple[int, int, str]]:
    """Return (width, height, fmt) for JPEG or PNG bytes without external deps."""
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        w, h = struct.unpack(">II", data[16:24])
        return (w, h, "png")
    if data.startswith(b"\xff\xd8"):
        i = 2
        n = len(data)
        while i + 4 <= n:
            if data[i] != 0xFF:
                i += 1
                continue
            while i < n and data[i] == 0xFF:
                i += 1
            if i >= n:
                break
            marker = data[i]
            i += 1
            if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
                continue
            if i + 2 > n:
                break
            seg_len = struct.unpack(">H", data[i : i + 2])[0]
            if seg_len < 2 or i + seg_len > n:
                break
            if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                if seg_len >= 7:
                    h, w = struct.unpack(">HH", data[i + 3 : i + 7])
                    return (w, h, "jpg")
            i += seg_len
    return None


def jpeg_info(data: bytes) -> Optional[Tuple[int, int, int]]:
    """Return (width, height, num_components) for baseline/progressive JPEG."""
    if not data.startswith(b"\xff\xd8"):
        return None
    i = 2
    n = len(data)
    while i + 4 <= n:
        if data[i] != 0xFF:
            i += 1
            continue
        while i < n and data[i] == 0xFF:
            i += 1
        if i >= n:
            break
        marker = data[i]
        i += 1
        if marker in (0xD8, 0xD9, 0x01) or (0xD0 <= marker <= 0xD7):
            continue
        if i + 2 > n:
            break
        seg_len = struct.unpack(">H", data[i : i + 2])[0]
        if seg_len < 2 or i + seg_len > n:
            break
        if marker in (0xC0, 0xC1, 0xC2, 0xC3):
            if seg_len >= 8:
                h, w, comps = struct.unpack(">HHB", data[i + 3 : i + 8])
                return (w, h, comps)
        i += seg_len
    return None


def detect_image_ext(data: bytes) -> str:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith(b"GIF8"):
        return ".gif"
    if data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return ".webp"
    return ".jpg"


def colored_pdf_with_images(
    width_pt: float,
    height_pt: float,
    rgb: Tuple[float, float, float],
    images: Sequence[Tuple[bytes, float, float, float, float, float]] = (),
) -> bytes:
    """Build a valid 1-page PDF with background color and optional lossless JPEG XObjects."""
    w = pdf_num(width_pt if width_pt > 1.0 else 595.0)
    h = pdf_num(height_pt if height_pt > 1.0 else 842.0)
    r = pdf_num(max(0.0, min(1.0, rgb[0])))
    g = pdf_num(max(0.0, min(1.0, rgb[1])))
    b = pdf_num(max(0.0, min(1.0, rgb[2])))

    cmd_lines = [f"q {r} {g} {b} rg 0 0 {w} {h} re f Q"]
    xobj_entries = []
    img_objs: List[bytes] = []

    for idx, (jpg_bytes, ix, iy, iw, ih, angle) in enumerate(images, start=1):
        info = jpeg_info(jpg_bytes)
        if not info:
            continue
        px_w, px_h, comps = info
        cs = "/DeviceRGB" if comps == 3 else ("/DeviceGray" if comps == 1 else "/DeviceCMYK")
        name = f"Im{idx}"
        obj_num = 4 + len(img_objs) + 1
        xobj_entries.append(f"/{name} {obj_num} 0 R")
        hdr = (
            f"<< /Type /XObject /Subtype /Image /Width {px_w} /Height {px_h} "
            f"/ColorSpace {cs} /BitsPerComponent 8 /Filter /DCTDecode /Length {len(jpg_bytes)} >>\nstream\n"
        ).encode("ascii")
        img_objs.append(hdr + jpg_bytes + b"\nendstream")

        pdf_y = height_pt - iy - ih
        if abs(angle) > 1e-4:
            cx = ix + iw * 0.5
            cy = height_pt - (iy + ih * 0.5)
            ca = math.cos(-angle)
            sa = math.sin(-angle)
            cmd_lines.append(
                f"q 1 0 0 1 {pdf_num(cx)} {pdf_num(cy)} cm "
                f"{pdf_num(ca)} {pdf_num(sa)} {pdf_num(-sa)} {pdf_num(ca)} 0 0 cm "
                f"{pdf_num(iw)} 0 0 {pdf_num(ih)} {pdf_num(-iw * 0.5)} {pdf_num(-ih * 0.5)} cm "
                f"/{name} Do Q"
            )
        else:
            cmd_lines.append(
                f"q {pdf_num(iw)} 0 0 {pdf_num(ih)} {pdf_num(ix)} {pdf_num(pdf_y)} cm /{name} Do Q"
            )

    content = ("\n".join(cmd_lines) + "\n").encode("ascii")
    res_dict = f"<< /XObject << {' '.join(xobj_entries)} >> >>" if xobj_entries else "<< >>"

    objs: List[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {w} {h}] /Resources {res_dict} /Contents 4 0 R >>".encode("ascii"),
        f"<< /Length {len(content)} >>\nstream\n".encode("ascii") + content + b"endstream",
    ] + img_objs

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for n, body in enumerate(objs, start=1):
        offsets.append(len(out))
        out.extend(f"{n} 0 obj\n".encode("ascii"))
        out.extend(body)
        out.extend(b"\nendobj\n")
    xref = len(out)
    total_objs = len(objs) + 1
    out.extend(f"xref\n0 {total_objs}\n0000000000 65535 f \n".encode("ascii"))
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode("ascii"))
    out.extend(f"trailer\n<< /Size {total_objs} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    return bytes(out)


def colored_blank_pdf(width_pt: float, height_pt: float, rgb: Tuple[float, float, float]) -> bytes:
    return colored_pdf_with_images(width_pt, height_pt, rgb, ())


def pdf_page_count(raw_pdf: bytes) -> int:
    if _pypdf is not None:
        try:
            return len(_pypdf.PdfReader(io.BytesIO(raw_pdf)).pages)
        except Exception:
            pass
    return 1


def impose_pdf_pages(
    raw_pdf: bytes,
    page_specs: List[Tuple[int, float, float, Tuple[float, float, float]]],
) -> bytes:
    """
    Build a lossless vector multi-page PDF where each output page matches the
    target canvas dimensions (dst_w_pt x dst_h_pt) and background color, with the
    source PDF page aspect-fit centered inside so strokes align pixel-perfectly.
    """
    if _pypdf is None:
        raise RuntimeError("pypdf is required for PDF background imposition: pip install pypdf")

    src_reader = _pypdf.PdfReader(io.BytesIO(raw_pdf))
    num_src = len(src_reader.pages)
    writer = _pypdf.PdfWriter()

    for src_idx, dst_w_pt, dst_h_pt, bg_rgb in page_specs:
        base_reader = _pypdf.PdfReader(io.BytesIO(colored_blank_pdf(dst_w_pt, dst_h_pt, bg_rgb)))
        dst_page = writer.add_page(base_reader.pages[0])

        if 0 <= src_idx < num_src:
            src_page = src_reader.pages[src_idx]
            try:
                if src_page.rotation:
                    src_page.transfer_rotation_to_content()
            except Exception:
                pass
            box = src_page.cropbox or src_page.mediabox
            llx = float(box.left)
            lly = float(box.bottom)
            src_w = float(box.width)
            src_h = float(box.height)
            if src_w > 0.0 and src_h > 0.0:
                s = min(dst_w_pt / src_w, dst_h_pt / src_h)
                tx = (dst_w_pt - src_w * s) * 0.5
                ty = (dst_h_pt - src_h * s) * 0.5
                tf = _pypdf.Transformation().translate(-llx, -lly).scale(s, s).translate(tx, ty)
                dst_page.merge_transformed_page(src_page, tf, expand=False)

    out_buf = io.BytesIO()
    writer.write(out_buf)
    return out_buf.getvalue()


# Minimal valid 1x1 white JPEG for fallback thumbnails
TINY_WHITE_JPG = bytes.fromhex(
    "ffd8ffe000104a46494600010100000100010000ffdb0043000302020302020303030304"
    "030304050805050404050a070706080c0a0c0c0b0a0b0b0d0e12100d0e110e0b0b101610"
    "1113141515150c0f171816141812141514ffc0000b080001000101011100ffc400140001"
    "00000000000000000000000000000009ffc4001410010000000000000000000000000000"
    "0000ffda0008010100003f00d2cf20ffd9"
)
