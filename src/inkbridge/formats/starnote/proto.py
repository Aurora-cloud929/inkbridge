"""Lossless, schema-free StarNote primitives (standard library only).

Protobuf fields stay ordered, including duplicates and unknown fields. Wire-2
values are opaque bytes: in particular no meaning is guessed for field 4.
Point headers and gaps are opaque; coordinates are views of original IEEE bits.
All point-container integers/floats use big endian; protobuf uses its own wire
encoding (fixed-width wire values are retained as bytes).
"""
from dataclasses import dataclass, field
import re
import struct
from typing import Iterable, Optional, Tuple, Union


class FormatError(ValueError):
    """Malformed or unrepresentable wire data."""


def _uint(value, bits, label):
    if not isinstance(value, int) or isinstance(value, bool) or not 0 <= value < 1 << bits:
        raise FormatError(f"{label} must be an unsigned {bits}-bit integer")
    return value


def _varint(value):
    _uint(value, 64, "varint")
    out = bytearray()
    while value > 127:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def _read_varint(data, pos):
    value = 0
    for i in range(10):
        if pos >= len(data):
            raise FormatError("truncated varint")
        b = data[pos]
        pos += 1
        if i == 9 and b > 1:
            raise FormatError("varint exceeds 64 bits")
        value |= (b & 127) << (7 * i)
        if not b & 128:
            return value, pos
    raise FormatError("unterminated varint")


@dataclass(frozen=True)
class ProtoField:
    number: int
    wire_type: int
    value: Union[int, bytes, Tuple['ProtoField', ...]]
    raw: bytes = field(default=b"", repr=False, compare=False)


def _parse_fields(data, pos, end_group, depth, max_depth):
    if depth > max_depth:
        raise FormatError("protobuf group nesting limit exceeded")
    fields = []
    while pos < len(data):
        start = pos
        key, pos = _read_varint(data, pos)
        number, wt = key >> 3, key & 7
        if not 1 <= number <= 0x1fffffff:
            raise FormatError("invalid protobuf field number")
        if wt == 4:
            if end_group != number:
                raise FormatError("unexpected or mismatched end group")
            return tuple(fields), pos
        if wt == 0:
            value, pos = _read_varint(data, pos)
        elif wt in (1, 5):
            size = 8 if wt == 1 else 4
            if pos + size > len(data):
                raise FormatError("truncated fixed-width field")
            value, pos = data[pos:pos + size], pos + size
        elif wt == 2:
            size, pos = _read_varint(data, pos)
            if size > len(data) - pos:
                raise FormatError("length-delimited field exceeds input")
            value, pos = data[pos:pos + size], pos + size
        elif wt == 3:
            value, pos = _parse_fields(data, pos, number, depth + 1, max_depth)
        else:
            raise FormatError(f"invalid protobuf wire type {wt}")
        fields.append(ProtoField(number, wt, value, data[start:pos]))
    if end_group is not None:
        raise FormatError("unterminated group")
    return tuple(fields), pos


def parse_protobuf(data: bytes, *, max_depth: int = 64) -> Tuple[ProtoField, ...]:
    """Parse every wire field strictly; accept legal nonminimal varints losslessly.

    Wire 0 values are uint64 integers, wire 1/2/5 values bytes, and wire 3
    values tuples of fields. Nested messages must be explicitly parsed by the
    caller; arbitrary bytes are never automatically interpreted as a message.
    """
    if not isinstance(max_depth, int) or max_depth < 0 or max_depth > 256:
        raise FormatError("max_depth must be between 0 and 256")
    return _parse_fields(bytes(data), 0, None, 0, max_depth)[0]


def _same_fields(a, b):
    # Dataclass equality deliberately ignores raw encoding details.
    return a == b


def encode_protobuf(fields: Iterable[ProtoField], *, preserve_raw: bool = True,
                    max_depth: int = 64) -> bytes:
    """Encode in supplied order, reusing valid raw encodings for unchanged fields.

    Replacing a field's semantic value automatically invalidates its old raw
    encoding. preserve_raw=False requests minimal varints instead.
    """
    if not isinstance(max_depth, int) or not 0 <= max_depth <= 256:
        raise FormatError("max_depth must be between 0 and 256")

    def encode(items, depth):
        if depth > max_depth:
            raise FormatError("protobuf group nesting limit exceeded")
        out = bytearray()
        for f in items:
            if not isinstance(f, ProtoField) or not 1 <= f.number <= 0x1fffffff:
                raise FormatError("invalid protobuf field")
            wt = f.wire_type
            key = _varint((f.number << 3) | wt) if wt in (0, 1, 2, 3, 5) else None
            if key is None:
                raise FormatError("invalid protobuf wire type")
            if wt == 0:
                payload = _varint(f.value)
            elif wt in (1, 2, 5):
                if not isinstance(f.value, bytes):
                    raise FormatError("byte-valued field requires bytes")
                if wt != 2 and len(f.value) != (8 if wt == 1 else 4):
                    raise FormatError("incorrect fixed-width field length")
                payload = (_varint(len(f.value)) if wt == 2 else b"") + f.value
            else:
                payload = encode(f.value, depth + 1) + _varint((f.number << 3) | 4)
            if preserve_raw and f.raw:
                original = parse_protobuf(f.raw, max_depth=max_depth - depth)
                if len(original) == 1 and _same_fields(original[0], f):
                    out.extend(f.raw)
                    continue
            out.extend(key + payload)
        return bytes(out)
    return encode(fields, 0)


HEADER_SIZE = 76
INDEX_ENTRY_SIZE = 44
POINT_SIZE = 16
_UUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\Z")


@dataclass(frozen=True)
class Point:
    """An exact >IffI record. f4 is an opaque uint32, not a guessed pressure.

    Keeping raw bits preserves NaNs (including signaling NaNs) and signed zero.
    """
    raw: bytes

    def __post_init__(self):
        if not isinstance(self.raw, bytes) or len(self.raw) != POINT_SIZE:
            raise FormatError("point must contain exactly 16 bytes")

    @classmethod
    def from_values(cls, elapsed: int, x: float, y: float, f4: int):
        _uint(elapsed, 32, "elapsed")
        _uint(f4, 32, "f4")
        try:
            return cls(struct.pack(">IffI", elapsed, x, y, f4))
        except (struct.error, OverflowError, TypeError) as exc:
            raise FormatError("invalid point values") from exc

    @property
    def elapsed(self):
        return struct.unpack_from(">I", self.raw)[0]

    @property
    def x(self):
        return struct.unpack_from(">f", self.raw, 4)[0]

    @property
    def y(self):
        return struct.unpack_from(">f", self.raw, 8)[0]

    @property
    def f4(self):
        return struct.unpack_from(">I", self.raw, 12)[0]


@dataclass(frozen=True)
class PointBlock:
    uuid: str
    points: Tuple[Point, ...]
    duration: int
    offset: Optional[int] = None

    @property
    def length(self):
        return len(self.points) * POINT_SIZE + 4


@dataclass(frozen=True)
class PointContainer:
    header: bytes
    blocks: Tuple[PointBlock, ...]
    # All bytes between header and index, including unindexed padding/gaps.
    payload: Optional[bytes] = field(default=None, repr=False)

    @property
    def point_count(self):
        return sum(len(block.points) for block in self.blocks)

    @property
    def index_start(self):
        return HEADER_SIZE + (len(self.payload) if self.payload is not None
                              else sum(b.length for b in self.blocks))


def _uuid_bytes(value):
    if not isinstance(value, str) or not _UUID.fullmatch(value):
        raise FormatError("index ID must be a 36-byte ASCII UUID")
    return value.encode("ascii")


def _check_ranges(ranges, index_start):
    previous_end = HEADER_SIZE
    for offset, length in sorted(ranges):
        if offset < HEADER_SIZE or length < 4 or (length - 4) % POINT_SIZE:
            raise FormatError("invalid point block offset or length")
        if offset + length > index_start:
            raise FormatError("point block exceeds payload")
        if offset < previous_end:
            raise FormatError("overlapping point blocks")
        previous_end = offset + length


def parse_point_container(data: bytes) -> PointContainer:
    """Parse header, indexed blocks and footer; retain index order and gaps."""
    data = bytes(data)
    if len(data) < HEADER_SIZE + 4:
        raise FormatError("truncated point container")
    index_start = struct.unpack_from(">I", data, len(data) - 4)[0]
    if not HEADER_SIZE <= index_start <= len(data) - 4:
        raise FormatError("index start out of bounds")
    if (len(data) - 4 - index_start) % INDEX_ENTRY_SIZE:
        raise FormatError("index length is not a multiple of 44")
    entries = []
    for pos in range(index_start, len(data) - 4, INDEX_ENTRY_SIZE):
        raw_id, offset, length = struct.unpack_from(">36sII", data, pos)
        try:
            uuid = raw_id.decode("ascii")
        except UnicodeDecodeError as exc:
            raise FormatError("non-ASCII index UUID") from exc
        _uuid_bytes(uuid)
        entries.append((uuid, offset, length))
    _check_ranges([(o, n) for _, o, n in entries], index_start)
    blocks = tuple(PointBlock(uuid,
                   tuple(Point(data[p:p + POINT_SIZE])
                         for p in range(offset, offset + length - 4, POINT_SIZE)),
                   struct.unpack_from(">I", data, offset + length - 4)[0], offset)
                   for uuid, offset, length in entries)
    return PointContainer(data[:HEADER_SIZE], blocks, data[HEADER_SIZE:index_start])


def encode_point_container(container: PointContainer, *, preserve_layout: bool = True) -> bytes:
    """Encode losslessly by default; preserve_layout=False compacts in index order.

    Existing payload is reused (including gaps), and blocks are written at their
    explicit offsets. Changes must remain in bounds and non-overlapping. For a
    new container without payload, offsets are computed consecutively.
    """
    if not isinstance(container.header, bytes) or len(container.header) != HEADER_SIZE:
        raise FormatError("point header must contain exactly 76 bytes")
    keep = preserve_layout and container.payload is not None
    body = bytearray(container.payload) if keep else bytearray()
    entries, ranges = [], []
    for block in container.blocks:
        uuid = _uuid_bytes(block.uuid)
        _uint(block.duration, 32, "duration")
        if any(not isinstance(p, Point) for p in block.points):
            raise FormatError("block points must be Point records")
        blob = b"".join(p.raw for p in block.points) + struct.pack(">I", block.duration)
        offset = block.offset if keep else HEADER_SIZE + len(body)
        _uint(offset, 32, "block offset")
        _uint(len(blob), 32, "block length")
        ranges.append((offset, len(blob)))
        entries.append(struct.pack(">36sII", uuid, offset, len(blob)))
        if keep:
            if offset < HEADER_SIZE or offset + len(blob) > HEADER_SIZE + len(body):
                raise FormatError("point block exceeds preserved payload")
            body[offset - HEADER_SIZE:offset - HEADER_SIZE + len(blob)] = blob
        else:
            body.extend(blob)
    index_start = HEADER_SIZE + len(body)
    _uint(index_start, 32, "index start")
    _check_ranges(ranges, index_start)
    return container.header + bytes(body) + b"".join(entries) + struct.pack(">I", index_start)
