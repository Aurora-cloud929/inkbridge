"""
GoodNotes 6 (.goodnotes, Schema 24) Reader, Writer, and Verifier.

Pure Python 3 (plus pypdf for multi-page PDF imposition).
Verified on real iPad GoodNotes 6 (Schema 24):
  - Pressure-sensitive vector strokes (bv4 LZ4 + TPL VECTOR_FORMAT / STROKE_FORMAT / VARWIDTH_FORMAT)
  - Native editable floating images (kind-1 with wrapper f4=att_uuid and attachment_event f12=b"")
  - Lossless multi-page vector PDF backgrounds (template_event 1-based pdf_page + attachment_event f12={1:1, 2:N})
  - Logical-to-blob attachment UUID mapping (handles real iPad exports where f1 != f2)
"""

from __future__ import annotations

import io
import math
import struct
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from ..ir import ImageElement, NoteDocument, NotePage, PdfBackground, Stroke, StrokePoint
from ..pdf_utils import (
    TINY_WHITE_JPG,
    colored_blank_pdf,
    colored_pdf_with_images,
    detect_image_ext,
    impose_pdf_pages,
    pdf_page_count,
)

# ---------------------------------------------------------------------------
# Constants (matching real iPad GoodNotes 6 Schema 24 exports)
# ---------------------------------------------------------------------------

GN_DPI_SCALE = 132.0 / 72.0  # GoodNotes canvas units per PDF point (11/6)
GN_A4_LONG = 1543.5          # Standard A4 long edge in GN units (841.91 pt * 11/6)

DOC_ID = 5_761_867_854_739_477_820
SCHEMA_VERSION = 24
WRAPPER_14 = 5381
EVENT_CLOCK_SEQ = 1
NOTE_CLOCK_SEQ = 2
ZINDEX_BATCH = 256_655_486
EVENT_TIME_MS = 1_796_144_518_197
BV4_CHUNK = 64 * 1024

STROKE_TPL_FORMAT = "vuA(v)A(S(uu))A(S(uuuu))vA(f)"
VARWIDTH_TPL_FORMAT = "vuA(v)A(S(uuuuu))A(S(uuuuuuuuuuu))A(S(uu))A(v)A(S(uu))A(S(uuuu))A(u)"
VECTOR_TPL_FORMAT = "vA(v)A(u)A(u)A(v)A(v)A(u)A(u)A(u)A(u)A(v)"


# ---------------------------------------------------------------------------
# Protobuf Wire-Format Encoder & Decoder
# ---------------------------------------------------------------------------

def pb_varint(v: int) -> bytes:
    if v < 0:
        v &= 0xFFFFFFFFFFFFFFFF
    out = bytearray()
    while True:
        b = v & 0x7F
        v >>= 7
        if v:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def pb_tag(field_num: int, wire_type: int) -> bytes:
    return pb_varint((field_num << 3) | wire_type)


def pb_varint_field(field_num: int, v: int) -> bytes:
    return pb_tag(field_num, 0) + pb_varint(v)


def pb_bytes_field(field_num: int, data: bytes) -> bytes:
    return pb_tag(field_num, 2) + pb_varint(len(data)) + data


def pb_str_field(field_num: int, s: str) -> bytes:
    return pb_bytes_field(field_num, s.encode("utf-8"))


def pb_f32_field(field_num: int, v: float) -> bytes:
    return pb_tag(field_num, 5) + struct.pack("<f", v)


def pb_f64_field(field_num: int, v: float) -> bytes:
    return pb_tag(field_num, 1) + struct.pack("<d", v)


def pb_record(msg: bytes) -> bytes:
    return pb_varint(len(msg)) + msg


def read_varint(buf: bytes, pos: int) -> Tuple[int, int]:
    shift = 0
    val = 0
    n = len(buf)
    while pos < n:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            return val, pos
        shift += 7
    raise ValueError("Truncated protobuf varint")


def parse_pb_fields(buf: bytes) -> List[Tuple[int, int, Any]]:
    pos = 0
    n = len(buf)
    out: List[Tuple[int, int, Any]] = []
    while pos < n:
        tag, pos = read_varint(buf, pos)
        fnum = tag >> 3
        wtype = tag & 7
        if wtype == 0:
            v, pos = read_varint(buf, pos)
            out.append((fnum, wtype, v))
        elif wtype == 1:
            out.append((fnum, wtype, buf[pos : pos + 8]))
            pos += 8
        elif wtype == 2:
            ln, pos = read_varint(buf, pos)
            out.append((fnum, wtype, buf[pos : pos + ln]))
            pos += ln
        elif wtype == 5:
            out.append((fnum, wtype, buf[pos : pos + 4]))
            pos += 4
        else:
            raise ValueError(f"Unsupported protobuf wire type {wtype}")
    return out


def iter_length_delimited(buf: bytes):
    pos = 0
    n = len(buf)
    while pos < n:
        ln, pos = read_varint(buf, pos)
        yield buf[pos : pos + ln]
        pos += ln


# ---------------------------------------------------------------------------
# Apple bv4 (LZ4 raw-block) Compressor & Decompressor
# ---------------------------------------------------------------------------

def _push_lz4_len(out: bytearray, length: int) -> None:
    while length >= 255:
        out.append(255)
        length -= 255
    out.append(length)


def compress_lz4_block(src: bytes) -> bytes:
    n = len(src)
    out = bytearray()
    if n < 13:
        out.append(min(15, n) << 4)
        if n >= 15:
            _push_lz4_len(out, n - 15)
        out.extend(src)
        return bytes(out)

    table = [-1] * 4096
    anchor = 0
    pos = 0
    max_end = n - 5
    mv = memoryview(src)

    while pos + 12 <= n:
        v = struct.unpack_from("<I", mv, pos)[0]
        h = ((v * 2654435761) & 0xFFFFFFFF) >> 20
        cand = table[h]
        table[h] = pos
        if cand >= 0 and (pos - cand) <= 0xFFFF and mv[cand : cand + 4] == mv[pos : pos + 4]:
            end = pos + 4
            while end < max_end and src[end - (pos - cand)] == src[end]:
                end += 1
            mlen = end - pos
            if mlen >= 4:
                lit_len = pos - anchor
                mt = mlen - 4
                out.append((min(15, lit_len) << 4) | min(15, mt))
                if lit_len >= 15:
                    _push_lz4_len(out, lit_len - 15)
                out.extend(mv[anchor:pos])
                offset = pos - cand
                out.append(offset & 0xFF)
                out.append((offset >> 8) & 0xFF)
                if mt >= 15:
                    _push_lz4_len(out, mt - 15)
                if pos + 6 <= n:
                    v2 = struct.unpack_from("<I", mv, pos + 2)[0]
                    table[((v2 * 2654435761) & 0xFFFFFFFF) >> 20] = pos + 2
                pos = end
                anchor = end
                continue
        pos += 1

    lit_len = n - anchor
    out.append(min(15, lit_len) << 4)
    if lit_len >= 15:
        _push_lz4_len(out, lit_len - 15)
    out.extend(mv[anchor:])
    return bytes(out)


def compress_bv4(data: bytes) -> bytes:
    out = bytearray()
    for off in range(0, len(data), BV4_CHUNK):
        chunk = data[off : off + BV4_CHUNK]
        comp = compress_lz4_block(chunk)
        if len(comp) < len(chunk):
            out.extend(b"bv41")
            out.extend(struct.pack("<II", len(chunk), len(comp)))
            out.extend(comp)
        else:
            out.extend(b"bv4-")
            out.extend(struct.pack("<I", len(chunk)))
            out.extend(chunk)
    out.extend(b"bv4$")
    return bytes(out)


def _decompress_lz4_block(src: bytes, expected: int, out: bytearray) -> None:
    start = len(out)
    pos = 0
    n = len(src)
    while pos < n:
        token = src[pos]
        pos += 1
        lit = token >> 4
        if lit == 15:
            while True:
                b = src[pos]
                pos += 1
                lit += b
                if b != 255:
                    break
        out.extend(src[pos : pos + lit])
        pos += lit
        if pos >= n:
            break
        offset = src[pos] | (src[pos + 1] << 8)
        pos += 2
        if offset == 0:
            raise ValueError("bv4 lz4 zero offset")
        mlen = token & 0x0F
        if mlen == 15:
            while True:
                b = src[pos]
                pos += 1
                mlen += b
                if b != 255:
                    break
        mlen += 4
        sidx = len(out) - offset
        if sidx < 0:
            raise ValueError("bv4 lz4 offset before start")
        if offset >= mlen:
            out.extend(out[sidx : sidx + mlen])
        else:
            for i in range(mlen):
                out.append(out[sidx + i])
    if len(out) - start != expected:
        raise ValueError(f"bv4 lz4 size mismatch {len(out) - start} != {expected}")


def decompress_bv4(blob: bytes) -> bytes:
    if blob[:4] == b"tpl\x00":
        return blob
    out = bytearray()
    pos = 0
    n = len(blob)
    while pos + 4 <= n:
        magic = blob[pos : pos + 4]
        if magic == b"bv4$":
            return bytes(out)
        if magic == b"bv41":
            raw_len, comp_len = struct.unpack_from("<II", blob, pos + 4)
            _decompress_lz4_block(blob[pos + 12 : pos + 12 + comp_len], raw_len, out)
            pos += 12 + comp_len
        elif magic == b"bv4-":
            raw_len = struct.unpack_from("<I", blob, pos + 4)[0]
            out.extend(blob[pos + 8 : pos + 8 + raw_len])
            pos += 8 + raw_len
        else:
            raise ValueError(f"Unknown bv4 magic: {magic!r}")
    return bytes(out)


# ---------------------------------------------------------------------------
# GoodNotes TPL Stroke Encoder & Decoder
# ---------------------------------------------------------------------------

def _wrap_tpl(fmt: str, payload: bytes) -> bytes:
    fmt_b = fmt.encode("ascii") + b"\x00"
    total = 8 + len(fmt_b) + len(payload)
    return b"tpl\x00" + struct.pack("<I", total) + fmt_b + payload


def _dedup_points_xyr(
    points_xyr: List[Tuple[float, float, float]], min_dist: float = 0.05
) -> List[Tuple[float, float, float]]:
    """Remove consecutive identical/near-identical points so TPL capsules never degenerate."""
    clean: List[Tuple[float, float, float]] = []
    for x, y, r in points_xyr:
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        rr = r if (math.isfinite(r) and r > 0.0) else 0.75
        if not clean or math.hypot(x - clean[-1][0], y - clean[-1][1]) >= min_dist:
            clean.append((x, y, rr))
    if not clean:
        return [(0.0, 0.0, 0.75), (0.1, 0.1, 0.75)]
    if len(clean) == 1:
        x0, y0, r0 = clean[0]
        return [(x0, y0, r0), (x0 + 0.1, y0 + 0.1, r0)]
    return clean


def encode_tpl_ballpoint(points: List[Tuple[float, float]], width: float) -> bytes:
    """Ballpoint stroke: STROKE_TPL_FORMAT = 'vuA(v)A(S(uu))A(S(uuuu))vA(f)'."""
    clean_xyr = _dedup_points_xyr([(x, y, 1.0) for x, y in points])
    pts = [(x, y) for x, y, _ in clean_xyr]
    w = width if (math.isfinite(width) and width > 0.0) else 1.5
    starts = [pts[0]]
    segments = [
        (
            (pts[i][0] + pts[i + 1][0]) * 0.5,
            (pts[i][1] + pts[i + 1][1]) * 0.5,
            pts[i + 1][0],
            pts[i + 1][1],
        )
        for i in range(len(pts) - 1)
    ]
    flags = [0] + [1] * len(segments)

    p = bytearray()
    p.extend(struct.pack("<Hf", 2, w))
    p.extend(struct.pack("<I", len(flags)))
    p.extend(struct.pack(f"<{len(flags)}H", *flags))
    p.extend(struct.pack("<I", len(starts)))
    for sx, sy in starts:
        p.extend(struct.pack("<ff", sx, sy))
    p.extend(struct.pack("<I", len(segments)))
    for seg in segments:
        p.extend(struct.pack("<ffff", *seg))
    p.extend(struct.pack("<HI", 1, 0))
    return _wrap_tpl(STROKE_TPL_FORMAT, bytes(p))


def _norm_angle(a: float) -> float:
    while a > math.pi:
        a -= 2.0 * math.pi
    while a < -math.pi:
        a += 2.0 * math.pi
    return a


def encode_tpl_vector(points_xyr: List[Tuple[float, float, float]]) -> bytes:
    """
    Encode pressure-varying vector stroke (GoodNotes 6 Schema-24 Fountain Pen).
    Matches real iPad GoodNotes 6 VECTOR_TPL_FORMAT byte-for-byte:
      vA(v)A(u)A(u)A(v)A(v)A(u)A(u)A(u)A(u)A(v)
    """
    pts = _dedup_points_xyr(points_xyr)
    n_seg = len(pts) - 1
    a0 = [0] + [1] * n_seg
    x0, y0, r0 = pts[0]
    a1 = [x0, y0, r0]
    a2: List[float] = []
    a3: List[int] = []
    a4: List[int] = []
    a5: List[float] = []
    a7: List[float] = []
    a8: List[float] = []
    a9: List[int] = []

    half_pi = math.pi * 0.5
    for i in range(n_seg):
        px0, py0, pr0 = pts[i]
        px1, py1, pr1 = pts[i + 1]
        cx = (px0 + px1) * 0.5
        cy = (py0 + py1) * 0.5
        cr = (pr0 + pr1) * 0.5
        a2.extend((cx, cy, cr, px1, py1, pr1))

        dx = px1 - px0
        dy = py1 - py0
        theta = math.atan2(dy, dx) if (abs(dx) > 1e-5 or abs(dy) > 1e-5) else 0.0
        a_left = _norm_angle(theta - half_pi)
        a_right = _norm_angle(theta + half_pi)

        cl = math.cos(a_left)
        sl = math.sin(a_left)
        cr_a = math.cos(a_right)
        sr_a = math.sin(a_right)

        p0lx, p0ly = px0 + pr0 * cl, py0 + pr0 * sl
        p0rx, p0ry = px0 + pr0 * cr_a, py0 + pr0 * sr_a
        p1rx, p1ry = px1 + pr1 * cr_a, py1 + pr1 * sr_a
        p1lx, p1ly = px1 + pr1 * cl, py1 + pr1 * sl

        # 5-op closed capsule: MoveTo(p0_left), Arc(P0), Cubic(right), Arc(P1), Cubic(left)
        a3.append(5)
        a4.extend((0, 3, 2, 3, 2))
        a5.extend((p0lx, p0ly))
        a8.extend((px0, py0, pr0, a_left, a_right))
        a9.append(1)
        a7.extend(
            (
                p0rx + (p1rx - p0rx) / 3.0,
                p0ry + (p1ry - p0ry) / 3.0,
                p0rx + 2.0 * (p1rx - p0rx) / 3.0,
                p0ry + 2.0 * (p1ry - p0ry) / 3.0,
                p1rx,
                p1ry,
            )
        )
        a8.extend((px1, py1, pr1, a_right, a_left))
        a9.append(1)
        a7.extend(
            (
                p1lx + (p0lx - p1lx) / 3.0,
                p1ly + (p0ly - p1ly) / 3.0,
                p1lx + 2.0 * (p0lx - p1lx) / 3.0,
                p1ly + 2.0 * (p0ly - p1ly) / 3.0,
                p0lx,
                p0ly,
            )
        )

    p = bytearray()
    p.extend(struct.pack("<H", 2))
    p.extend(struct.pack("<I", len(a0)))
    p.extend(struct.pack(f"<{len(a0)}H", *a0))
    p.extend(struct.pack("<I3f", len(a1), *a1))
    p.extend(struct.pack("<I", len(a2)))
    p.extend(struct.pack(f"<{len(a2)}f", *a2))
    p.extend(struct.pack("<I", len(a3)))
    p.extend(struct.pack(f"<{len(a3)}H", *a3))
    p.extend(struct.pack("<I", len(a4)))
    p.extend(struct.pack(f"<{len(a4)}H", *a4))
    p.extend(struct.pack("<I", len(a5)))
    p.extend(struct.pack(f"<{len(a5)}f", *a5))
    p.extend(struct.pack("<I", 0))
    p.extend(struct.pack("<I", len(a7)))
    p.extend(struct.pack(f"<{len(a7)}f", *a7))
    p.extend(struct.pack("<I", len(a8)))
    p.extend(struct.pack(f"<{len(a8)}f", *a8))
    p.extend(struct.pack("<I", len(a9)))
    p.extend(struct.pack(f"<{len(a9)}H", *a9))
    return _wrap_tpl(VECTOR_TPL_FORMAT, bytes(p))


def _parse_tpl_format(fmt: str):
    pos = 0
    n = len(fmt)

    def parse_node():
        nonlocal pos
        ch = fmt[pos]
        if ch in ("A", "S"):
            pos += 1
            if fmt[pos] != "(":
                raise ValueError("tpl expected '('")
            pos += 1
            kids = []
            while fmt[pos] != ")":
                kids.append(parse_node())
            pos += 1
            return (ch, kids)
        pos += 1
        return ("scalar", ch)

    nodes = []
    while pos < n:
        nodes.append(parse_node())
    return nodes


_TPL_SCALAR = {"c": ("<B", 1), "j": ("<h", 2), "v": ("<H", 2), "i": ("<i", 4), "u": ("<I", 4), "I": ("<q", 8), "U": ("<Q", 8), "f": ("<d", 8)}


def decode_tpl(img: bytes) -> Tuple[str, list]:
    if len(img) < 9 or img[:4] != b"tpl\x00":
        raise ValueError("Invalid TPL header")
    nul = img.index(0, 8)
    fmt = img[8:nul].decode("ascii")
    pos = nul + 1
    nodes = _parse_tpl_format(fmt)

    def read_node(node):
        nonlocal pos
        kind = node[0]
        if kind == "A":
            cnt = struct.unpack_from("<I", img, pos)[0]
            pos += 4
            kid = node[1][0]
            return [read_node(kid) for _ in range(cnt)]
        if kind == "S":
            return [read_node(k) for k in node[1]]
        sf, sz = _TPL_SCALAR[node[1]]
        v = struct.unpack_from(sf, img, pos)[0]
        pos += sz
        return v

    return fmt, [read_node(nd) for nd in nodes]


def _u32_to_f32(v: int) -> float:
    return struct.unpack("<f", struct.pack("<I", v & 0xFFFFFFFF))[0]


def decode_gn_stroke_blob(blob: bytes) -> Tuple[List[StrokePoint], float]:
    """Decode a GoodNotes 6 bv4+TPL stroke blob into (StrokePoints with pressure, nominal width)."""
    img = decompress_bv4(blob)
    fmt, vals = decode_tpl(img)

    if fmt == VECTOR_TPL_FORMAT and len(vals) >= 4:
        triples: List[Tuple[float, float, float]] = []
        # A[1] (vals[2]): start point [x0, y0, r0]
        raw_start = vals[2]
        if len(raw_start) >= 3:
            sx = _u32_to_f32(raw_start[0])
            sy = _u32_to_f32(raw_start[1])
            sr = _u32_to_f32(raw_start[2])
            if math.isfinite(sx) and math.isfinite(sy):
                triples.append((sx, sy, sr if (math.isfinite(sr) and sr > 0.0) else 0.78))
        # A[2] (vals[3]): segment pairs [cx, cy, cr, ex, ey, er] (6 floats per segment)
        raw_nodes = vals[3]
        if len(raw_nodes) >= 6 and len(raw_nodes) % 6 == 0:
            for i in range(0, len(raw_nodes), 6):
                cx = _u32_to_f32(raw_nodes[i])
                cy = _u32_to_f32(raw_nodes[i + 1])
                cr = _u32_to_f32(raw_nodes[i + 2])
                ex = _u32_to_f32(raw_nodes[i + 3])
                ey = _u32_to_f32(raw_nodes[i + 4])
                er = _u32_to_f32(raw_nodes[i + 5])
                if triples and math.isfinite(cx) and math.isfinite(cy) and math.isfinite(ex) and math.isfinite(ey):
                    lx, ly, _ = triples[-1]
                    if abs((lx + ex) * 0.5 - cx) > 0.05 or abs((ly + ey) * 0.5 - cy) > 0.05:
                        triples.append((cx, cy, cr if (math.isfinite(cr) and cr > 0.0) else 0.78))
                if math.isfinite(ex) and math.isfinite(ey):
                    triples.append((ex, ey, er if (math.isfinite(er) and er > 0.0) else 0.78))
        else:
            for i in range(0, len(raw_nodes) - 2, 3):
                x = _u32_to_f32(raw_nodes[i])
                y = _u32_to_f32(raw_nodes[i + 1])
                hw = _u32_to_f32(raw_nodes[i + 2])
                if math.isfinite(x) and math.isfinite(y):
                    triples.append((x, y, hw if (math.isfinite(hw) and hw > 0.0) else 0.78))
        if not triples:
            return [], 1.5
        max_hw = max(t[2] for t in triples)
        mean_hw = sum(t[2] for t in triples) / len(triples)
        nom_w = max(0.3, min(60.0, max_hw * 2.0))
        pts = [
            StrokePoint(x=t[0], y=t[1], pressure=max(0.15, min(1.0, t[2] / max(max_hw, 1e-4))))
            for t in triples
        ]
        if mean_hw > 0 and max_hw / mean_hw < 1.05:
            # Uniform width stroke
            pts = [StrokePoint(x=t[0], y=t[1], pressure=0.75) for t in triples]
            nom_w = max(0.3, min(60.0, mean_hw * 2.0))
        return pts, nom_w

    if fmt == STROKE_TPL_FORMAT and len(vals) >= 5:
        width = max(0.3, min(60.0, _u32_to_f32(vals[1])))
        starts = [(_u32_to_f32(s[0]), _u32_to_f32(s[1])) for s in vals[3] if len(s) >= 2]
        segs = [(_u32_to_f32(s[0]), _u32_to_f32(s[1]), _u32_to_f32(s[2]), _u32_to_f32(s[3])) for s in vals[4] if len(s) >= 4]
        if not starts:
            return [], width
        pts = [StrokePoint(starts[0][0], starts[0][1], 0.75)]
        for cx, cy, ex, ey in segs:
            lx, ly = pts[-1].x, pts[-1].y
            if abs((lx + ex) * 0.5 - cx) > 1e-2 or abs((ly + ey) * 0.5 - cy) > 1e-2:
                pts.append(StrokePoint(cx, cy, 0.75))
            pts.append(StrokePoint(ex, ey, 0.75))
        return pts, width

    if fmt == VARWIDTH_TPL_FORMAT and len(vals) >= 5:
        width = max(0.3, min(60.0, _u32_to_f32(vals[1])))
        starts = [(_u32_to_f32(s[0]), _u32_to_f32(s[1])) for s in vals[3] if len(s) >= 2]
        if not starts:
            return [], width
        pts = [StrokePoint(starts[0][0], starts[0][1], 0.75)]
        for s in vals[4]:
            if len(s) >= 11:
                pts.append(StrokePoint(_u32_to_f32(s[6]), _u32_to_f32(s[7]), 0.75))
        return pts, width

    return [], 1.5


# ---------------------------------------------------------------------------
# UUID / Clock Helpers
# ---------------------------------------------------------------------------

def _decrement_last_byte(uuid_str: str) -> str:
    b = bytearray(bytes.fromhex(uuid_str.replace("-", "")))
    b[15] = (b[15] - 1) & 0xFF
    h = b.hex().upper()
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


def _increment_last_byte(uuid_str: str) -> str:
    b = bytearray(bytes.fromhex(uuid_str.replace("-", "")))
    b[15] = (b[15] + 1) & 0xFF
    h = b.hex().upper()
    return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"


class _IdGen:
    def __init__(self, seed: int = 0x1A2B3C4D):
        self.state = seed & 0xFFFFFFFFFFFFFFFF
        self.actor_counter = 1

    @classmethod
    def for_page(cls, page_idx: int) -> "_IdGen":
        return cls(0x5F3759DF ^ ((page_idx + 1) * 0x9E3779B97F4A7C15))

    def uuid(self, min_last_byte: int = 0) -> str:
        self.state = (self.state * 6364136223846793005 + 1442695040888963407) & 0xFFFFFFFFFFFFFFFF
        a = self.state
        self.state = (self.state * 6364136223846793005 + 1442695040888963407) & 0xFFFFFFFFFFFFFFFF
        b = self.state
        raw = bytearray(struct.pack(">QQ", a, b))
        raw[6] = (raw[6] & 0x0F) | 0x40
        raw[8] = (raw[8] & 0x3F) | 0x80
        if min_last_byte and raw[15] < min_last_byte:
            raw[15] = min_last_byte
        h = raw.hex().upper()
        return f"{h[0:8]}-{h[8:12]}-{h[12:16]}-{h[16:20]}-{h[20:32]}"

    def clock(self, seq: int) -> bytes:
        # CRITICAL: clock.f2 MUST be uint32 (<= 0xFFFFFFFF) or iOS GoodNotes 6 crashes!
        self.state = (self.state * 6364136223846793005 + 1442695040888963407) & 0xFFFFFFFFFFFFFFFF
        actor = ((self.state >> 32) & 0xFFFFFFFF) or self.actor_counter
        self.actor_counter += 1
        return pb_varint_field(1, seq) + pb_varint_field(2, actor)

    def event_clock(self) -> bytes:
        return self.clock(EVENT_CLOCK_SEQ)

    def note_clock(self) -> bytes:
        return self.clock(NOTE_CLOCK_SEQ)


# ---------------------------------------------------------------------------
# GoodNotes 6 Reader
# ---------------------------------------------------------------------------

def _is_trivial_blank_pdf(raw: bytes) -> bool:
    """Detect tiny solid-color blank PDFs (< 1200 bytes with no fonts/XObjects) vs real PDFs."""
    if len(raw) > 1200:
        return False
    if b"/Font" in raw or b"/XObject" in raw or b"/Image" in raw:
        return False
    return pdf_page_count(raw) == 1


def _parse_color_msg(buf: bytes) -> Tuple[float, float, float, float]:
    fs = {f: v for f, _, v in parse_pb_fields(buf)}
    r = struct.unpack("<f", fs[1])[0] if 1 in fs and isinstance(fs[1], bytes) and len(fs[1]) == 4 else 0.0
    g = struct.unpack("<f", fs[2])[0] if 2 in fs and isinstance(fs[2], bytes) and len(fs[2]) == 4 else 0.0
    b = struct.unpack("<f", fs[3])[0] if 3 in fs and isinstance(fs[3], bytes) and len(fs[3]) == 4 else 0.0
    a = struct.unpack("<f", fs[4])[0] if 4 in fs and isinstance(fs[4], bytes) and len(fs[4]) == 4 else 1.0
    return (max(0.0, min(1.0, r)), max(0.0, min(1.0, g)), max(0.0, min(1.0, b)), max(0.0, min(1.0, a)))


def _parse_theme_bg_rgb(buf: bytes) -> Tuple[float, float, float]:
    """Decode GoodNotes 6 page theme background color (supports nested c1/c2 and flat color_msg)."""
    fs = {f: v for f, _, v in parse_pb_fields(buf)}
    if 2 in fs and isinstance(fs[2], bytes):
        inner = {f: v for f, _, v in parse_pb_fields(fs[2])}
        if 2 in inner and isinstance(inner[2], bytes):
            return _parse_color_msg(inner[2])[:3]
        if 1 in inner and isinstance(inner[1], bytes):
            return _parse_color_msg(inner[1])[:3]
    if 1 in fs and isinstance(fs[1], bytes) and len(fs[1]) == 4:
        return _parse_color_msg(buf)[:3]
    return (1.0, 1.0, 1.0)


def read_goodnotes(
    path: Path,
    *,
    page_filter: Optional[List[int]] = None,
    include_images: bool = True,
) -> NoteDocument:
    """Read a GoodNotes 6 (.goodnotes, Schema 24) notebook into the unified IR."""
    path = Path(path)
    with zipfile.ZipFile(path, "r") as z:
        names = set(z.namelist())
        title = path.stem

        # Map attachment UUIDs in ZIP
        blob_paths: Dict[str, str] = {}
        if "index.attachments.pb" in names:
            for rec in iter_length_delimited(z.read("index.attachments.pb")):
                fs = {f: v for f, _, v in parse_pb_fields(rec)}
                if 1 in fs and 2 in fs:
                    blob_paths[fs[1].decode("utf-8")] = fs[2].decode("utf-8")

        note_paths: Dict[str, str] = {}
        note_order_fallback: List[str] = []
        if "index.notes.pb" in names:
            for rec in iter_length_delimited(z.read("index.notes.pb")):
                fs = {f: v for f, _, v in parse_pb_fields(rec)}
                if 1 in fs and 2 in fs:
                    uid = fs[1].decode("utf-8")
                    note_paths[uid] = fs[2].decode("utf-8")
                    note_order_fallback.append(uid)

        # Parse index.events.pb
        logical_to_blob: Dict[str, str] = {}
        templates: Dict[str, Tuple[str, int, float, float]] = {}  # cfg -> (logical_att, pdf_page_1based, w, h)
        page_bindings: List[Tuple[str, str, str, Tuple[float, float, float]]] = []  # (ordering, page_uuid, cfg_uuid, bg_rgb)

        if "index.events.pb" in names:
            for rec in iter_length_delimited(z.read("index.events.pb")):
                for fnum, wt, val in parse_pb_fields(rec):
                    if wt != 2:
                        continue
                    if fnum == 30:  # document_event
                        sub = {f: v for f, _, v in parse_pb_fields(val)}
                        if 2 in sub:
                            t_sub = {f: v for f, _, v in parse_pb_fields(sub[2])}
                            if 1 in t_sub:
                                t_str = t_sub[1].decode("utf-8", errors="ignore").strip()
                                if t_str:
                                    title = t_str
                    elif fnum == 6:  # attachment_event
                        sub = {f: v for f, _, v in parse_pb_fields(val)}
                        if 1 in sub and 2 in sub:
                            logical_to_blob[sub[1].decode("utf-8")] = sub[2].decode("utf-8")
                    elif fnum == 2:  # template_event
                        sub = {f: v for f, _, v in parse_pb_fields(val)}
                        cfg_uid = sub.get(2, b"").decode("utf-8")
                        att_uid = sub.get(4, b"").decode("utf-8")
                        pdf_pg = int(sub.get(5, 1))
                        gw, gh = 1122.0, 1452.0
                        if 8 in sub and isinstance(sub[8], bytes):
                            df = {f: v for f, _, v in parse_pb_fields(sub[8])}
                            if 1 in df and isinstance(df[1], bytes) and len(df[1]) == 4:
                                gw = struct.unpack("<f", df[1])[0]
                            if 2 in df and isinstance(df[2], bytes) and len(df[2]) == 4:
                                gh = struct.unpack("<f", df[2])[0]
                        if cfg_uid:
                            templates[cfg_uid] = (att_uid, max(1, pdf_pg), gw, gh)
                    elif fnum == 54:  # page_binding_event
                        sub = {f: v for f, _, v in parse_pb_fields(val)}
                        page_prev = sub.get(2, b"").decode("utf-8")
                        if not page_prev:
                            continue
                        puuid = _increment_last_byte(page_prev)
                        if puuid not in note_paths and page_prev in note_paths:
                            puuid = page_prev
                        cfg_uid = ""
                        if 3 in sub:
                            c_sub = {f: v for f, _, v in parse_pb_fields(sub[3])}
                            cfg_uid = c_sub.get(1, b"").decode("utf-8")
                        ordering = ""
                        if 4 in sub:
                            o_sub = {f: v for f, _, v in parse_pb_fields(sub[4])}
                            ordering = o_sub.get(1, b"").decode("utf-8")
                        bg_rgb = (1.0, 1.0, 1.0)
                        if 17 in sub and isinstance(sub[17], bytes):
                            f17 = {f: v for f, _, v in parse_pb_fields(sub[17])}
                            if 1 in f17 and isinstance(f17[1], bytes):
                                bg_rgb = _parse_theme_bg_rgb(f17[1])
                        page_bindings.append((ordering, puuid, cfg_uid, bg_rgb))

        if page_bindings:
            page_bindings.sort(key=lambda x: x[0])
        else:
            page_bindings = [(f"{i:04d}", u, "", (1.0, 1.0, 1.0)) for i, u in enumerate(note_order_fallback)]

        def resolve_attachment_bytes(att_uid: str) -> Optional[Tuple[str, bytes]]:
            blob_uid = logical_to_blob.get(att_uid, att_uid)
            zp = blob_paths.get(blob_uid) or f"attachments/{blob_uid}"
            if zp in names:
                return blob_uid, z.read(zp)
            zp2 = f"attachments/{att_uid}"
            if zp2 in names:
                return att_uid, z.read(zp2)
            return None

        thumb_bytes = z.read("thumbnail.jpg") if "thumbnail.jpg" in names else None
        pdf_attachments: Dict[str, bytes] = {}
        pages: List[NotePage] = []

        for idx, (_ord, puuid, cfg_uid, bg_rgb) in enumerate(page_bindings, start=1):
            if page_filter is not None and idx not in page_filter:
                continue
            gw, gh = 1122.0, 1452.0
            pdf_bg = None
            if cfg_uid in templates:
                att_logical, pdf_pg_1, gw, gh = templates[cfg_uid]
                resolved = resolve_attachment_bytes(att_logical)
                if resolved is not None:
                    blob_uid, raw_att = resolved
                    if raw_att.startswith(b"%PDF-") and not _is_trivial_blank_pdf(raw_att):
                        pdf_attachments[blob_uid] = raw_att
                        pdf_bg = PdfBackground(pdf_id=blob_uid, page_index=max(0, pdf_pg_1 - 1))

            strokes: List[Stroke] = []
            images: List[ImageElement] = []
            npath = note_paths.get(puuid) or f"notes/{puuid}"
            if npath in names:
                recs = list(iter_length_delimited(z.read(npath)))
                for i in range(0, len(recs) - 1, 2):
                    # Deleted objects remain in the GoodNotes event snapshot with
                    # field 3 = 1 on their wrapper header; do not resurrect them.
                    header_fs = parse_pb_fields(recs[i])
                    if any(f == 3 and wt == 0 and val == 1 for f, wt, val in header_fs):
                        continue
                    content_fs = parse_pb_fields(recs[i + 1])
                    for fnum, wt, val in content_fs:
                        if wt != 2:
                            continue
                        if fnum == 7:  # stroke_content
                            sf = {f: v for f, _, v in parse_pb_fields(val)}
                            blob = sf.get(2)
                            if not isinstance(blob, bytes) or not blob:
                                continue
                            pts, nom_w = decode_gn_stroke_blob(blob)
                            if not pts:
                                continue
                            rgba = _parse_color_msg(sf[4]) if 4 in sf and isinstance(sf[4], bytes) else (0.0, 0.0, 0.0, 1.0)
                            pen_f3 = sf.get(3)
                            pen_type = "highlighter" if (pen_f3 == 2 or rgba[3] < 0.75) else ("fountain" if pen_f3 == 1 else "ballpoint")
                            strokes.append(Stroke(points=pts, width=nom_w, rgba=rgba, pen_type=pen_type))
                        elif fnum == 1 and include_images:  # image_content
                            imf = {f: v for f, _, v in parse_pb_fields(val)}
                            att_uid = imf.get(4, b"").decode("utf-8", errors="ignore")
                            resolved = resolve_attachment_bytes(att_uid) if att_uid else None
                            if resolved is None:
                                continue
                            blob_uid, img_bytes = resolved
                            ix = iy = iw = ih = angle = 0.0
                            if 2 in imf and isinstance(imf[2], bytes):
                                f2 = {f: v for f, _, v in parse_pb_fields(imf[2])}
                                if 1 in f2:
                                    p_xy = {f: v for f, _, v in parse_pb_fields(f2[1])}
                                    ix = struct.unpack("<f", p_xy[1])[0] if 1 in p_xy else 0.0
                                    iy = struct.unpack("<f", p_xy[2])[0] if 2 in p_xy else 0.0
                                if 2 in f2:
                                    p_wh = {f: v for f, _, v in parse_pb_fields(f2[2])}
                                    iw = struct.unpack("<f", p_wh[1])[0] if 1 in p_wh else 0.0
                                    ih = struct.unpack("<f", p_wh[2])[0] if 2 in p_wh else 0.0
                            if 3 in imf and isinstance(imf[3], bytes):
                                f3 = {f: v for f, _, v in parse_pb_fields(imf[3])}
                                if 2 in f3:
                                    p_wh = {f: v for f, _, v in parse_pb_fields(f3[2])}
                                    aw = struct.unpack("<f", p_wh[1])[0] if 1 in p_wh else iw
                                    ah = struct.unpack("<f", p_wh[2])[0] if 2 in p_wh else ih
                                    if aw > 0 and ah > 0:
                                        iw, ih = aw, ah
                                if 1 in f3:
                                    p_c = {f: v for f, _, v in parse_pb_fields(f3[1])}
                                    cx = struct.unpack("<f", p_c[1])[0] if 1 in p_c else (ix + iw * 0.5)
                                    cy = struct.unpack("<f", p_c[2])[0] if 2 in p_c else (iy + ih * 0.5)
                                    ix = cx - iw * 0.5
                                    iy = cy - ih * 0.5
                                if 3 in f3 and isinstance(f3[3], bytes) and len(f3[3]) == 4:
                                    angle = struct.unpack("<f", f3[3])[0]
                            if iw > 0 and ih > 0:
                                ext = detect_image_ext(img_bytes)
                                images.append(
                                    ImageElement(
                                        filename=f"{blob_uid}{ext}",
                                        data=img_bytes,
                                        x=ix,
                                        y=iy,
                                        w=iw,
                                        h=ih,
                                        angle_rad=angle,
                                        z_order=len(images),
                                    )
                                )

            pages.append(
                NotePage(
                    page_number=idx,
                    width=gw,
                    height=gh,
                    bg_rgb=bg_rgb,
                    strokes=strokes,
                    images=images,
                    pdf_bg=pdf_bg,
                    thumbnail=thumb_bytes if idx == 1 else None,
                )
            )

    return NoteDocument(
        title=title,
        pages=pages,
        pdf_attachments=pdf_attachments,
        source_format="goodnotes",
    )


# ---------------------------------------------------------------------------
# GoodNotes 6 Writer (Schema 24, Real iPad Verified)
# ---------------------------------------------------------------------------

def _attachment_format(data: bytes) -> int:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return 0
    if data.startswith(b"\xff\xd8\xff"):
        return 1
    if data.startswith(b"%PDF-"):
        return 3
    if data.startswith(b"GIF8"):
        return 5
    return 0


def _color_msg(rgba: Tuple[float, float, float, float]) -> bytes:
    return (
        pb_f32_field(1, max(0.0, min(1.0, rgba[0])))
        + pb_f32_field(2, max(0.0, min(1.0, rgba[1])))
        + pb_f32_field(3, max(0.0, min(1.0, rgba[2])))
        + pb_f32_field(4, max(0.0, min(1.0, rgba[3])))
    )


def _notes_zindex(ordinal: int) -> bytes:
    """
    Encode real GoodNotes 6 Schema-24 z-index CRDT rank:
      message ZIndex { Entry f1 = 1; }
      message Entry  { uint32 rank = 1; uint32 tie = 2; }  // rank omitted when 0 (proto3)
    Higher rank renders on top (images emitted first with lower rank, strokes on top).
    """
    rank = max(0, ordinal - 1)
    tie = (ZINDEX_BATCH + ordinal * 2654435761) & 0xFFFFFFFF
    if tie == 0:
        tie = 1
    entry = (pb_varint_field(1, rank) if rank > 0 else b"") + pb_varint_field(2, tie)
    return pb_bytes_field(1, entry)


def _wrapper_rec(obj_uuid: str, clock: bytes, ordinal: int, att_uuid: Optional[str] = None) -> bytes:
    att_field = pb_str_field(4, att_uuid) if att_uuid else b""
    return (
        pb_str_field(1, obj_uuid)
        + pb_bytes_field(2, clock)
        + att_field
        + pb_varint_field(8, DOC_ID)
        + pb_varint_field(9, ordinal)
        + pb_varint_field(14, WRAPPER_14)
        + pb_varint_field(16, SCHEMA_VERSION)
    )


def _stroke_content(
    obj_uuid: str,
    stroke: Stroke,
    scale: float,
    clock: bytes,
    ordinal: int,
    stroke_mode: str = "vector",
) -> bytes:
    pts = list(stroke.points)
    if len(pts) == 1:
        pts.append(StrokePoint(pts[0].x + 0.1, pts[0].y + 0.1, pts[0].pressure))

    rgba = stroke.rgba
    if stroke_mode == "vector":
        # Always encode via iPad-verified VECTOR_TPL_FORMAT + f3=1 (Fountain Pen).
        # Ballpoint & highlighter use uniform half-width so they remain 100% crash-free
        # on iOS GoodNotes 6 while preserving exact visual appearance.
        pts_xyr = []
        for pt in pts:
            if stroke.pen_type in ("ballpoint", "highlighter"):
                hw = max(0.25, stroke.width * scale * 0.5)
            else:
                p_mult = max(0.45, min(1.15, 0.40 + 0.60 * pt.pressure))
                hw = max(0.25, stroke.width * p_mult * scale * 0.5)
            pts_xyr.append((pt.x * scale, pt.y * scale, hw))
        if stroke.pen_type == "highlighter" and rgba[3] > 0.5:
            rgba = (rgba[0], rgba[1], rgba[2], 0.4)
        tpl_img = encode_tpl_vector(pts_xyr)
        pen_field = pb_varint_field(3, 1)
    else:
        pts_xy = [(pt.x * scale, pt.y * scale) for pt in pts]
        mean_p = sum(pt.pressure for pt in pts) / max(len(pts), 1)
        p_mult = max(0.55, min(1.05, 0.45 + 0.55 * mean_p))
        tpl_img = encode_tpl_ballpoint(pts_xy, max(0.3, stroke.width * p_mult * scale))
        pen_field = b""

    blob = compress_bv4(tpl_img)
    inner = (
        pb_str_field(1, obj_uuid)
        + pb_bytes_field(2, blob)
        + pen_field
        + pb_bytes_field(4, _color_msg(rgba))
        + pb_bytes_field(6, b"")
        + pb_bytes_field(7, _notes_zindex(ordinal))
        + pb_bytes_field(9, b"")
        + pb_bytes_field(15, clock)
        + pb_bytes_field(20, b"")
        + pb_varint_field(21, SCHEMA_VERSION)
    )
    return pb_bytes_field(7, inner)


def _image_content(
    obj_uuid: str,
    att_uuid: str,
    x: float,
    y: float,
    w: float,
    h: float,
    angle: float,
    clock: bytes,
    ordinal: int,
    fmt: int,
) -> bytes:
    pt_xy = pb_f32_field(1, x) + pb_f32_field(2, y)
    pt_wh = pb_f32_field(1, w) + pb_f32_field(2, h)
    frame = pb_bytes_field(1, pt_xy) + pb_bytes_field(2, pt_wh)
    center = pb_f32_field(1, x + w * 0.5) + pb_f32_field(2, y + h * 0.5)
    rot_field = pb_f32_field(3, angle) if abs(angle) >= 0.01 else b""
    actual = pb_bytes_field(1, center) + pb_bytes_field(2, pt_wh) + rot_field

    inner = (
        pb_str_field(1, obj_uuid)
        + pb_bytes_field(2, frame)
        + pb_bytes_field(3, actual)
        + pb_str_field(4, att_uuid)
        + pb_bytes_field(5, _notes_zindex(ordinal))
        + pb_varint_field(6, fmt)
        + pb_bytes_field(15, clock)
        + pb_varint_field(18, SCHEMA_VERSION)
    )
    return pb_bytes_field(1, inner)


def _clock_wrap2(ids: _IdGen) -> bytes:
    return pb_bytes_field(2, ids.event_clock())


def _clock_wrap12(ids: _IdGen) -> bytes:
    return pb_varint_field(1, 1) + pb_bytes_field(2, ids.event_clock())


def _event_record(outer_uuid: str, field_num: int, inner: bytes) -> bytes:
    return pb_str_field(1, outer_uuid) + pb_bytes_field(field_num, inner)


def _document_event(ids: _IdGen, doc_uuid: str, title: str, now_ms: int) -> bytes:
    title_msg = pb_str_field(1, title or "Document") + pb_bytes_field(2, ids.event_clock())
    shared_uuid = ids.uuid()
    shared = pb_str_field(1, shared_uuid) + pb_bytes_field(2, ids.event_clock())
    shared2 = pb_str_field(1, shared_uuid) + pb_bytes_field(2, ids.event_clock())
    pref = pb_str_field(1, "P") + pb_bytes_field(2, ids.event_clock())
    inner = (
        pb_str_field(1, doc_uuid)
        + pb_bytes_field(2, title_msg)
        + pb_bytes_field(3, shared)
        + pb_bytes_field(6, pref)
        + pb_bytes_field(7, shared2)
        + pb_str_field(9, "auto")
        + pb_f64_field(10, float(now_ms))
        + pb_str_field(11, ids.uuid())
        + pb_varint_field(13, DOC_ID)
        + pb_varint_field(14, max(0, now_ms - 1))
        + pb_bytes_field(17, b"")
        + pb_bytes_field(18, b"")
        + pb_bytes_field(19, _clock_wrap2(ids))
        + pb_varint_field(20, SCHEMA_VERSION)
    )
    return _event_record(doc_uuid, 30, inner)


def _attachment_event(
    ids: _IdGen,
    doc_uuid: str,
    att_uuid: str,
    size: int,
    now_ms: int,
    *,
    is_pdf: bool = True,
    pdf_pages: int = 1,
) -> bytes:
    # CRITICAL: images MUST have f12 = b""; PDFs have f12 = {1: 1, 2: pdf_pages}!
    f12_val = (pb_varint_field(1, 1) + pb_varint_field(2, max(1, pdf_pages))) if is_pdf else b""
    inner = (
        pb_str_field(1, att_uuid)
        + pb_str_field(2, att_uuid)
        + pb_varint_field(5, size)
        + pb_str_field(6, doc_uuid)
        + pb_f64_field(10, float(now_ms))
        + pb_str_field(11, ids.uuid())
        + pb_bytes_field(12, f12_val)
        + pb_varint_field(14, DOC_ID)
        + pb_varint_field(15, max(0, now_ms - 1))
        + pb_varint_field(16, SCHEMA_VERSION)
    )
    return _event_record(att_uuid, 6, inner)


def _template_event(
    ids: _IdGen,
    doc_uuid: str,
    cfg_uuid: str,
    att_uuid: str,
    gn_w: float,
    gn_h: float,
    now_ms: int,
    pdf_page: int = 1,
) -> bytes:
    dims = pb_f32_field(1, gn_w) + pb_f32_field(2, gn_h)
    inner = (
        pb_str_field(1, doc_uuid)
        + pb_str_field(2, cfg_uuid)
        + pb_str_field(4, att_uuid)
        + pb_varint_field(5, max(1, int(pdf_page)))
        + pb_varint_field(6, 1)
        + pb_bytes_field(8, dims)
        + pb_str_field(9, ids.uuid())
        + pb_f64_field(10, float(now_ms))
        + pb_str_field(11, ids.uuid())
        + pb_bytes_field(12, _clock_wrap2(ids))
        + pb_bytes_field(13, _clock_wrap12(ids))
        + pb_varint_field(15, DOC_ID)
        + pb_varint_field(16, max(0, now_ms - 1))
        + pb_bytes_field(17, _clock_wrap12(ids))
        + pb_bytes_field(19, _clock_wrap2(ids))
        + pb_varint_field(21, SCHEMA_VERSION)
    )
    return _event_record(cfg_uuid, 2, inner)


def _page_binding_event(
    ids: _IdGen,
    doc_uuid: str,
    page_prev: str,
    cfg_uuid: str,
    page_index: int,
    bg_rgb: Tuple[float, float, float],
    now_ms: int,
) -> bytes:
    cfg_ref = pb_str_field(1, cfg_uuid) + pb_bytes_field(2, ids.event_clock())
    ordering = pb_str_field(1, f"4Ka{page_index + 1:04d}") + pb_bytes_field(2, ids.event_clock())
    c1 = _color_msg((0.86667, 0.86667, 0.86667, 1.0))
    c2 = _color_msg((bg_rgb[0], bg_rgb[1], bg_rgb[2], 1.0))
    f17_inner = pb_bytes_field(1, pb_bytes_field(2, pb_bytes_field(1, c1) + pb_bytes_field(2, c2)))
    f17 = f17_inner + pb_bytes_field(2, ids.event_clock())
    inner = (
        pb_str_field(1, doc_uuid)
        + pb_str_field(2, page_prev)
        + pb_bytes_field(3, cfg_ref)
        + pb_bytes_field(4, ordering)
        + pb_f64_field(10, float(now_ms))
        + pb_str_field(11, ids.uuid())
        + pb_varint_field(13, DOC_ID)
        + pb_varint_field(14, max(0, now_ms - 1))
        + pb_varint_field(15, SCHEMA_VERSION)
        + pb_bytes_field(17, f17)
    )
    return _event_record(page_prev, 54, inner)


def _current_page_event(ids: _IdGen, doc_uuid: str, page_prev: str, now_ms: int) -> bytes:
    inner = (
        pb_str_field(1, doc_uuid)
        + pb_str_field(2, page_prev)
        + pb_f64_field(10, float(now_ms))
        + pb_str_field(11, ids.uuid())
        + pb_varint_field(13, DOC_ID)
        + pb_varint_field(14, max(0, now_ms - 1))
        + pb_varint_field(15, SCHEMA_VERSION)
    )
    return _event_record(doc_uuid, 10, inner)


def _notes_update_event(ids: _IdGen, doc_uuid: str, page_uuid: str, now_ms: int) -> bytes:
    inner = (
        pb_str_field(1, page_uuid)
        + pb_f64_field(10, float(now_ms))
        + pb_str_field(11, ids.uuid())
        + pb_varint_field(13, DOC_ID)
        + pb_varint_field(14, max(0, now_ms - 1))
        + pb_varint_field(15, SCHEMA_VERSION)
        + pb_str_field(16, doc_uuid)
    )
    return _event_record(page_uuid, 102, inner)


def write_goodnotes(
    doc: NoteDocument,
    out_path: Path,
    *,
    stroke_mode: str = "vector",
    image_mode: str = "native",
) -> dict:
    """Write a unified IR NoteDocument to a GoodNotes 6 (.goodnotes, Schema 24) archive."""
    ids = _IdGen()
    page_uuids: List[str] = [ids.uuid(min_last_byte=1) for _ in doc.pages]
    page_dims: List[Tuple[float, float, float]] = []
    bg_templates: Dict[Tuple, Tuple[str, int]] = {}
    bg_pdf_blobs: List[Tuple[str, bytes, int]] = []  # (att_uuid, pdf_bytes, num_pages)
    page_bg_keys: List[Tuple] = []

    pdf_groups: Dict[str, List[Tuple[Tuple, int, float, float, Tuple[float, float, float]]]] = {}
    pdf_group_seen: Dict[Tuple, Tuple[str, int]] = {}
    pdf_att_uuids: Dict[str, str] = {}
    pdf_bg_pages_count = 0

    total_images = 0
    for p_idx, page in enumerate(doc.pages):
        long_edge = max(page.width, page.height, 1.0)
        scale = GN_A4_LONG / long_edge
        gn_w = page.width * scale
        gn_h = page.height * scale
        page_dims.append((gn_w, gn_h, scale))

        r8, g8, b8 = round(page.bg_rgb[0] * 255), round(page.bg_rgb[1] * 255), round(page.bg_rgb[2] * 255)
        if page.pdf_bg and page.pdf_bg.pdf_id in doc.pdf_attachments:
            pid = page.pdf_bg.pdf_id
            bg_key = ("pdf_bg", pid, page.pdf_bg.page_index, round(gn_w * 10), round(gn_h * 10), r8, g8, b8)
            if bg_key not in pdf_group_seen:
                if pid not in pdf_att_uuids:
                    pdf_att_uuids[pid] = ids.uuid()
                    pdf_groups[pid] = []
                out_page_num = len(pdf_groups[pid]) + 1
                pdf_groups[pid].append((bg_key, page.pdf_bg.page_index, gn_w / GN_DPI_SCALE, gn_h / GN_DPI_SCALE, page.bg_rgb))
                pdf_group_seen[bg_key] = (pdf_att_uuids[pid], out_page_num)
                bg_templates[bg_key] = pdf_group_seen[bg_key]
            pdf_bg_pages_count += 1
        elif image_mode == "pdf" and page.images:
            bg_key = ("page_img", p_idx)
            pdf_scale = scale / GN_DPI_SCALE
            pdf_imgs = [
                (im.data, im.x * pdf_scale, im.y * pdf_scale, im.w * pdf_scale, im.h * pdf_scale, im.angle_rad)
                for im in page.images
            ]
            att_uuid = ids.uuid()
            pdf_bytes = colored_pdf_with_images(gn_w / GN_DPI_SCALE, gn_h / GN_DPI_SCALE, page.bg_rgb, pdf_imgs)
            bg_templates[bg_key] = (att_uuid, 1)
            bg_pdf_blobs.append((att_uuid, pdf_bytes, 1))
            total_images += len(page.images)
        else:
            bg_key = ("blank", round(gn_w * 10), round(gn_h * 10), r8, g8, b8)
            if bg_key not in bg_templates:
                att_uuid = ids.uuid()
                pdf_bytes = colored_blank_pdf(gn_w / GN_DPI_SCALE, gn_h / GN_DPI_SCALE, page.bg_rgb)
                bg_templates[bg_key] = (att_uuid, 1)
                bg_pdf_blobs.append((att_uuid, pdf_bytes, 1))
        page_bg_keys.append(bg_key)

    for pid, specs_with_keys in pdf_groups.items():
        att_uuid = pdf_att_uuids[pid]
        specs = [(src_idx, w_pt, h_pt, rgb) for (_, src_idx, w_pt, h_pt, rgb) in specs_with_keys]
        imposed_bytes = impose_pdf_pages(doc.pdf_attachments[pid], specs)
        bg_pdf_blobs.append((att_uuid, imposed_bytes, len(specs)))

    attachments: List[Tuple[str, bytes, int]] = []  # (att_uuid, raw, pdf_pages_if_pdf)
    img_att_map: Dict[int, Tuple[str, int]] = {}  # id(img.data) or hash -> (att_uuid, fmt)
    img_hash_map: Dict[bytes, Tuple[str, int]] = {}

    def register_img(img: ImageElement) -> Tuple[str, int]:
        key = img.data[:64] + struct.pack("<I", len(img.data))
        if key not in img_hash_map:
            att_uuid = ids.uuid()
            fmt = _attachment_format(img.data)
            img_hash_map[key] = (att_uuid, fmt)
            attachments.append((att_uuid, img.data, 0))
        return img_hash_map[key]

    if image_mode == "native":
        for page in doc.pages:
            if page.bg_image is not None:
                register_img(page.bg_image)
            for img in page.images:
                register_img(img)

    for att_uuid, pdf_bytes, n_pgs in bg_pdf_blobs:
        attachments.append((att_uuid, pdf_bytes, n_pgs))

    page_blobs: List[bytes] = []
    total_strokes = 0

    for p_idx, (page, (gn_w, gn_h, scale)) in enumerate(zip(doc.pages, page_dims)):
        pids = _IdGen.for_page(p_idx)
        stream = bytearray()
        ordinal = 1

        if image_mode == "native":
            page_imgs: List[ImageElement] = []
            if page.bg_image is not None:
                page_imgs.append(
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
            page_imgs.extend(page.images)
            for img in page_imgs:
                obj_uuid = pids.uuid()
                clk = pids.note_clock()
                att_uuid, fmt = register_img(img)
                rec = _image_content(
                    obj_uuid=obj_uuid,
                    att_uuid=att_uuid,
                    x=img.x * scale,
                    y=img.y * scale,
                    w=img.w * scale,
                    h=img.h * scale,
                    angle=img.angle_rad,
                    clock=clk,
                    ordinal=ordinal,
                    fmt=fmt,
                )
                stream.extend(pb_record(_wrapper_rec(obj_uuid, clk, ordinal, att_uuid=att_uuid)))
                stream.extend(pb_record(rec))
                ordinal += 1
                total_images += 1

        for st in page.strokes:
            if not st.points:
                continue
            obj_uuid = pids.uuid()
            clk = pids.note_clock()
            rec = _stroke_content(obj_uuid, st, scale, clk, ordinal, stroke_mode=stroke_mode)
            stream.extend(pb_record(_wrapper_rec(obj_uuid, clk, ordinal)))
            stream.extend(pb_record(rec))
            ordinal += 1
            total_strokes += 1

        page_blobs.append(bytes(stream))

    schema_pb = pb_varint_field(1, SCHEMA_VERSION)
    index_notes = bytearray()
    for puuid in page_uuids:
        index_notes.extend(pb_record(pb_str_field(1, puuid) + pb_str_field(2, f"notes/{puuid}")))

    index_atts = bytearray()
    for att_uuid, _, _ in attachments:
        index_atts.extend(pb_record(pb_str_field(1, att_uuid) + pb_str_field(2, f"attachments/{att_uuid}")))

    events = bytearray()
    doc_uuid = ids.uuid()
    now_ms = EVENT_TIME_MS
    events.extend(pb_record(_document_event(ids, doc_uuid, doc.title, now_ms)))
    now_ms += 1

    for att_uuid, raw, n_pgs in attachments:
        is_pdf = raw.startswith(b"%PDF-")
        events.extend(
            pb_record(_attachment_event(ids, doc_uuid, att_uuid, len(raw), now_ms, is_pdf=is_pdf, pdf_pages=max(1, n_pgs)))
        )
        now_ms += 1

    cfg_uuids: Dict[Tuple, str] = {}
    first_page_prev = None
    for p_idx, (page, puuid, bg_key, (gn_w, gn_h, _)) in enumerate(zip(doc.pages, page_uuids, page_bg_keys, page_dims)):
        if bg_key not in cfg_uuids:
            cfg_uuid = ids.uuid()
            bg_att_uuid, bg_pdf_page = bg_templates[bg_key]
            events.extend(
                pb_record(_template_event(ids, doc_uuid, cfg_uuid, bg_att_uuid, gn_w, gn_h, now_ms, pdf_page=bg_pdf_page))
            )
            now_ms += 1
            cfg_uuids[bg_key] = cfg_uuid

        page_prev = _decrement_last_byte(puuid)
        if first_page_prev is None:
            first_page_prev = page_prev
        events.extend(pb_record(_page_binding_event(ids, doc_uuid, page_prev, cfg_uuids[bg_key], p_idx, page.bg_rgb, now_ms)))
        now_ms += 1

    if first_page_prev is not None:
        events.extend(pb_record(_current_page_event(ids, doc_uuid, first_page_prev, now_ms)))
        now_ms += 1

    for puuid in page_uuids:
        events.extend(pb_record(_notes_update_event(ids, doc_uuid, puuid, now_ms)))
        now_ms += 1

    thumbnail = TINY_WHITE_JPG
    for page in doc.pages:
        if page.thumbnail and page.thumbnail.startswith(b"\xff\xd8\xff"):
            thumbnail = page.thumbnail
            break

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("document.info.pb", b"")
        zf.writestr("index.search.pb", b"")
        zf.writestr("index.notes.pb", bytes(index_notes))
        for puuid, blob in zip(page_uuids, page_blobs):
            zf.writestr(f"notes/{puuid}", blob)
        zf.writestr("index.events.pb", bytes(events))
        zf.writestr("thumbnail.jpg", thumbnail)
        zf.writestr("index.attachments.pb", bytes(index_atts))
        for att_uuid, raw, _ in attachments:
            zf.writestr(f"attachments/{att_uuid}", raw)
        zf.writestr("schema.pb", schema_pb)

    return {
        "format": "goodnotes",
        "title": doc.title,
        "pages": len(doc.pages),
        "pdf_bg_pages": pdf_bg_pages_count,
        "strokes": total_strokes,
        "images": total_images,
        "attachments": len(attachments),
        "output_bytes": out_path.stat().st_size,
        "stroke_mode": stroke_mode,
        "image_mode": image_mode,
    }


def verify_goodnotes(gn_path: Path) -> dict:
    """Verify GoodNotes 6 Schema-24 invariants that prevent iOS crashes."""
    if not gn_path.exists() or gn_path.stat().st_size == 0:
        raise ValueError("Output .goodnotes file missing or empty")

    with zipfile.ZipFile(gn_path, "r") as z:
        bad = z.testzip()
        if bad is not None:
            raise ValueError(f"Corrupted ZIP entry: {bad}")
        names = set(z.namelist())
        for req in ("schema.pb", "index.notes.pb", "index.events.pb", "index.attachments.pb", "thumbnail.jpg"):
            if req not in names:
                raise ValueError(f"Missing required entry: {req}")

        schema_fields = {f: v for f, _, v in parse_pb_fields(z.read("schema.pb"))}
        if schema_fields.get(1) != 24:
            raise ValueError(f"Unexpected schema version: {schema_fields.get(1)} (expected 24)")

        note_files = []
        for rec in iter_length_delimited(z.read("index.notes.pb")):
            fs = {f: v for f, _, v in parse_pb_fields(rec)}
            p = fs[2].decode("utf-8")
            if p not in names:
                raise ValueError(f"Missing note blob: {p}")
            note_files.append(p)

        att_is_pdf: Dict[str, bool] = {}
        att_pdf_pages: Dict[str, int] = {}
        att_blob_count = 0
        for rec in iter_length_delimited(z.read("index.attachments.pb")):
            fs = {f: v for f, _, v in parse_pb_fields(rec)}
            uid = fs[1].decode("utf-8")
            p = fs[2].decode("utf-8")
            if p not in names:
                raise ValueError(f"Missing attachment blob: {p}")
            raw = z.read(p)
            is_pdf = raw.startswith(b"%PDF-")
            blob_name = Path(p).name
            att_blob_count += 1
            for key in (uid, blob_name):
                att_is_pdf[key] = is_pdf
                if is_pdf:
                    att_pdf_pages[key] = pdf_page_count(raw)

        logical_to_blob: Dict[str, str] = {}
        for rec in iter_length_delimited(z.read("index.events.pb")):
            for fnum, wtype, val in parse_pb_fields(rec):
                if fnum == 6 and wtype == 2:
                    d = {f: v for f, _, v in parse_pb_fields(val)}
                    l_uid = d.get(1, b"").decode("utf-8", errors="ignore")
                    b_uid = d.get(2, b"").decode("utf-8", errors="ignore") or l_uid
                    logical_to_blob[l_uid] = b_uid
                    f12 = d.get(12, b"")
                    if b_uid in att_is_pdf:
                        if not att_is_pdf[b_uid] and f12 != b"":
                            raise ValueError(f"Image attachment {l_uid} has non-empty f12={f12.hex()} (crashes iOS GN6!)")
                        if att_is_pdf[b_uid] and not f12:
                            raise ValueError(f"PDF attachment {l_uid} has empty f12")

        for rec in iter_length_delimited(z.read("index.events.pb")):
            for fnum, wtype, val in parse_pb_fields(rec):
                if fnum == 2 and wtype == 2:
                    d = {f: v for f, _, v in parse_pb_fields(val)}
                    l_uid = d.get(4, b"").decode("utf-8", errors="ignore")
                    b_uid = logical_to_blob.get(l_uid, l_uid)
                    pdf_pg = int(d.get(5, 0))
                    if b_uid not in att_is_pdf or not att_is_pdf[b_uid]:
                        raise ValueError(f"Template references missing/non-PDF attachment: {l_uid}")
                    max_p = att_pdf_pages.get(b_uid, 1)
                    if not (1 <= pdf_pg <= max_p):
                        raise ValueError(f"Template pdf_page {pdf_pg} out of range 1..{max_p} for {b_uid}")

        total_strokes = 0
        total_images = 0
        deleted_objects = 0
        for nf in note_files:
            recs = list(iter_length_delimited(z.read(nf)))
            if len(recs) % 2 != 0:
                raise ValueError(f"Odd record count ({len(recs)}) in {nf}")
            for i in range(0, len(recs), 2):
                header_fs = parse_pb_fields(recs[i])
                if any(f == 3 and wt == 0 and val == 1 for f, wt, val in header_fs):
                    deleted_objects += 1
                    continue
                w_fields = {f: v for f, _, v in header_fs}
                c_fields = {f: v for f, _, v in parse_pb_fields(recs[i + 1])}
                if 2 in w_fields:
                    clk = {f: v for f, _, v in parse_pb_fields(w_fields[2])}
                    if clk.get(2, 0) > 0xFFFFFFFF:
                        raise ValueError(f"64-bit clock actor in {nf}: {clk.get(2)} (crashes iOS GN6!)")
                if 1 in c_fields:
                    total_images += 1
                    if 4 not in w_fields:
                        raise ValueError(f"Image wrapper in {nf} missing f4 att_uuid (crashes iOS GN6!)")
                    ic = {f: (wt, v) for f, wt, v in parse_pb_fields(c_fields[1])}
                    if 5 in ic and ic[5][0] == 2:
                        zf = parse_pb_fields(ic[5][1])
                        if not zf or zf[0][0] != 1 or zf[0][1] != 2:
                            raise ValueError(f"Invalid image zindex wire format in {nf}")
                elif 7 in c_fields:
                    total_strokes += 1
                    sc = {f: v for f, _, v in parse_pb_fields(c_fields[7])}
                    if 7 in sc:
                        zf = parse_pb_fields(sc[7])
                        if not zf or zf[0][0] != 1 or zf[0][1] != 2:
                            raise ValueError(f"Invalid stroke zindex wire format in {nf}")
                    blob = sc.get(2, b"")
                    if not blob:
                        raise ValueError(f"Empty stroke blob in {nf}")
                    fmt, vals = decode_tpl(decompress_bv4(blob))
                    if fmt == VECTOR_TPL_FORMAT:
                        if vals[0] != 2:
                            raise ValueError(f"Invalid VECTOR_TPL version {vals[0]} in {nf} (expected 2)")
                        n_seg = len(vals[4])
                        if len(vals[1]) != (1 + n_seg if n_seg > 0 else 0):
                            raise ValueError(f"VECTOR_TPL A[0] mismatch in {nf}: {len(vals[1])} vs {1 + n_seg}")
                        if n_seg > 0 and (len(vals[2]) != 3 or len(vals[3]) != 6 * n_seg):
                            raise ValueError(f"VECTOR_TPL A[1]/A[2] mismatch in {nf}")
                    elif fmt == STROKE_TPL_FORMAT:
                        if vals[0] != 2:
                            raise ValueError(f"Invalid STROKE_TPL version {vals[0]} in {nf} (expected 2)")
                        if len(vals[2]) != (1 + len(vals[4]) if vals[3] else 0):
                            raise ValueError(f"STROKE_TPL flags mismatch in {nf}")

        return {
            "verified": True,
            "format": "goodnotes",
            "pages": len(note_files),
            "strokes": total_strokes,
            "images": total_images,
            "deleted_objects": deleted_objects,
            "attachments": att_blob_count,
            "size_mb": round(gn_path.stat().st_size / (1024 * 1024), 2),
        }
