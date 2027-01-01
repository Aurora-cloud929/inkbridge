"""Small Microsoft Ink Serialized Format writer for OneNote InkDrawing.Data.

ISF specification, sections on drawing attributes, stroke descriptors and
packet data. Coordinates/diameters are HIMETRIC, pressures use the default
0..1023 metric. Each pen-down is an ISF stroke, even a single-point dot.
Only our own subset is accepted by the structural verifier below.
"""
from __future__ import annotations

import io
import struct

HIMETRIC_PER_PT = 2540.0 / 72.0
DRAW_TABLE, DRAW_BLOCK, DESCRIPTOR, STYLE_INDEX, STROKE = 2, 3, 5, 9, 10
PRESSURE, COLOR, WIDTH, HEIGHT, FLAGS, TRANSPARENCY, ROP = 56, 68, 69, 70, 72, 80, 87


def _uint(n: int) -> bytes:
    if not 0 <= n <= 0xffffffff:
        raise ValueError("ISF unsigned integer outside range")
    data = bytearray()
    while n >= 128:
        data.append(128 | (n & 127))
        n >>= 7
    data.append(n)
    return bytes(data)


def _block(tag, data):
    return bytes([tag]) + _uint(len(data)) + data


def _style(stroke, factor):
    r, g, b, a = (min(255, max(0, round(x * 255))) for x in stroke.rgba)
    diameter = max(1, round(stroke.width * factor))
    # Anti-aliased pen. Uniform pens still carry every pressure sample.
    flags = 16 if stroke.pen_type == "fountain" else 20
    data = bytes([FLAGS, flags, COLOR]) + _uint(r | (g << 8) | (b << 16))
    if a != 255:
        data += bytes([TRANSPARENCY]) + _uint(255 - a)
    if stroke.pen_type == "highlighter":
        data += bytes([ROP]) + struct.pack("<I", 9)  # R2_MASKPEN
    return data + bytes([WIDTH]) + _uint(diameter) + bytes([HEIGHT]) + _uint(diameter)


def _channel(values):
    # ISF bit packing, no delta transform. A zero width denotes 32 bits.
    if min(values) >= -32768 and max(values) <= 32767:
        return b"\x10" + struct.pack(f">{len(values)}h", *values)
    return b"\x00" + struct.pack(f">{len(values)}i", *values)


def encode(strokes, scale, left, top):
    """Local ink coordinates relative to the OneNote object's position."""
    factor = scale * HIMETRIC_PER_PT
    styles = {}
    records = bytearray()
    current = 0
    for stroke in strokes:
        if not stroke.points:
            raise ValueError("Empty ink stroke")
        style = _style(stroke, factor)
        idx = styles.setdefault(style, len(styles))
        if current != idx:
            records.extend(bytes([STYLE_INDEX]) + _uint(idx))
            current = idx
        pts = stroke.points
        xs = [round((p.x - left) * factor) for p in pts]
        ys = [round((p.y - top) * factor) for p in pts]
        ps = [max(0, min(1023, round(p.pressure * 1023))) for p in pts]
        records.extend(_block(STROKE, _uint(len(pts)) + _channel(xs) + _channel(ys) + _channel(ps)))
    if not records:
        raise ValueError("Empty ink drawing")
    if len(styles) == 1:
        drawing = _block(DRAW_BLOCK, next(iter(styles)))
    else:
        drawing = _block(DRAW_TABLE, b"".join(_uint(len(s)) + s for s in styles))
    # X, Y are implicit. Normal pressure is the only extra packet property.
    return _block(0, drawing + _block(DESCRIPTOR, bytes([PRESSURE])) + records)


def _take(stream, count=1):
    data = stream.read(count)
    if len(data) != count:
        raise ValueError("Truncated ISF")
    return data


def _number(stream):
    value = 0
    for shift in range(0, 35, 7):
        n = _take(stream)[0]
        value |= (n & 127) << shift
        if n < 128 and value <= 0xffffffff:
            return value
    raise ValueError("Invalid ISF integer")


def _payload(stream):
    return io.BytesIO(_take(stream, _number(stream)))


def _read_style(stream):
    values = {}
    while (key := stream.read(1)):
        tag = key[0]
        if tag not in (FLAGS, COLOR, WIDTH, HEIGHT, TRANSPARENCY, ROP) or tag in values:
            raise ValueError("Unknown/duplicate ISF drawing attribute")
        values[tag] = int.from_bytes(_take(stream, 4), "little") if tag == ROP else _number(stream)
    if not (values.get(WIDTH) and values.get(HEIGHT) and FLAGS in values and COLOR in values):
        raise ValueError("Incomplete ISF drawing attributes")
    return values


def decode(data):
    """Yield style and X/Y/pressure arrays, checking all byte boundaries."""
    source = io.BytesIO(data)
    if _number(source) != 0:
        raise ValueError("Unexpected ISF version")
    body = _payload(source)
    if source.read(1):
        raise ValueError("Extra bytes after ISF")
    tag = _number(body)
    table = _payload(body)
    if tag == DRAW_BLOCK:
        styles = [_read_style(table)]
    elif tag == DRAW_TABLE:
        styles = []
        while table.tell() < len(table.getbuffer()):
            styles.append(_read_style(_payload(table)))
    else:
        raise ValueError("Missing ISF drawing attributes")
    if _take(body, 3) != bytes([DESCRIPTOR, 1, PRESSURE]):
        raise ValueError("Missing pressure descriptor")
    idx = 0
    while (key := body.read(1)):
        if key[0] == STYLE_INDEX:
            idx = _number(body)
            key = _take(body)
        if key[0] != STROKE or idx >= len(styles):
            raise ValueError("Invalid ISF stroke or style index")
        record = _payload(body)
        n = _number(record)
        if not n:
            raise ValueError("Empty ISF stroke")
        channels = []
        for _ in range(3):
            bits = _take(record)[0]
            if bits not in (0, 16):
                raise ValueError("Invalid ISF packet encoding")
            samples = _take(record, n * (2 if bits else 4))
            channels.append(struct.unpack(f">{n}{'h' if bits else 'i'}", samples))
        if record.read(1) or min(channels[2]) < 0 or max(channels[2]) > 1023:
            raise ValueError("Invalid ISF stroke length or pressure")
        yield styles[idx], *channels
