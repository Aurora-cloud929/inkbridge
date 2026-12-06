"""Native StarNote image assets and original-PDF page bindings.

Standard library only. Helpers return archive entries/models, never touch disk.
Observed against the supplied sample and native /tmp/backup.note export.
Images use shape type 19 plus a two-corner point block; PDF backgrounds use
virtual/page fields 9/10/11, retaining the original PDF rather than rendering ink.
Callers still assemble note/page metadata, ZIPs and layer ordering.
"""
from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import PurePosixPath
import struct
from typing import Mapping, Tuple
import uuid
import xml.etree.ElementTree as ET
import zlib

from .proto import (FormatError, ProtoField, Point, PointBlock,
                             encode_protobuf, parse_protobuf)


def _id(value):
    if not isinstance(value, str) or not value or any(c in value for c in '/\\\x00#') or value in ('.', '..'):
        raise FormatError('unsafe identifier')
    return value


def _filename(value):
    if not isinstance(value, str) or not value or PurePosixPath(value).name != value or '\\' in value or '\x00' in value or value in ('.', '..'):
        raise FormatError('expected a safe filename without directories')
    return value


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode()


def _text(number, value):
    return ProtoField(number, 2, value.encode())


def _replace(fields, replacements):
    """Replace known singular fields while retaining unknown fields/order."""
    out, seen = [], set()
    for f in fields:
        if f.number in replacements:
            if f.number not in seen:
                out.append(replacements[f.number])
                seen.add(f.number)
        else:
            out.append(f)
    out.extend(v for k, v in replacements.items() if k not in seen)
    return tuple(out)


def image_dimensions(data: bytes) -> Tuple[str, int, int]:
    """Read PNG/JPEG dimensions without reencoding; reject truncated headers.

    PNG chunks and CRCs are validated in full. JPEG dimensions are read from a
    SOF marker, not by decoding entropy-coded image data.
    """
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        pos, width, height, ended, saw_data = 8, None, None, False, False
        while pos < len(data):
            if pos + 12 > len(data):
                raise FormatError('truncated PNG chunk')
            size = struct.unpack_from('>I', data, pos)[0]
            kind = data[pos + 4:pos + 8]
            end = pos + 12 + size
            if end > len(data):
                raise FormatError('PNG chunk exceeds input')
            chunk = data[pos + 8:pos + 8 + size]
            if zlib.crc32(kind + chunk) & 0xffffffff != struct.unpack_from('>I', data, end - 4)[0]:
                raise FormatError('PNG CRC mismatch')
            if pos == 8 and kind != b'IHDR':
                raise FormatError('PNG must begin with IHDR')
            if kind == b'IHDR':
                if width is not None or size != 13:
                    raise FormatError('invalid PNG IHDR')
                width, height = struct.unpack_from('>II', chunk)
            if kind == b'IDAT':
                saw_data = True
            pos = end
            if kind == b'IEND':
                if size or pos != len(data):
                    raise FormatError('invalid PNG end')
                ended = True
                break
        if not ended or not saw_data or not width or not height:
            raise FormatError('incomplete PNG')
        return 'png', width, height
    if data.startswith(b'\xff\xd8'):
        pos = 2
        dimensions = None
        while pos < len(data):
            if data[pos] != 0xff:
                raise FormatError('invalid JPEG marker')
            while pos < len(data) and data[pos] == 0xff:
                pos += 1
            if pos >= len(data):
                break
            marker = data[pos]
            pos += 1
            if marker in (0xd9, 0xda):
                break
            if marker == 0x01 or 0xd0 <= marker <= 0xd7:
                continue
            if pos + 2 > len(data):
                raise FormatError('truncated JPEG segment')
            length = struct.unpack_from('>H', data, pos)[0]
            if length < 2 or pos + length > len(data):
                raise FormatError('JPEG segment exceeds input')
            if marker in (0xc0, 0xc1, 0xc2, 0xc3, 0xc5, 0xc6, 0xc7, 0xc9, 0xca, 0xcb, 0xcd, 0xce, 0xcf):
                if length < 8:
                    raise FormatError('invalid JPEG SOF')
                height, width = struct.unpack_from('>HH', data, pos + 3)
                dimensions = width, height
            pos += length
        if dimensions is None or not all(dimensions) or not data.endswith(b'\xff\xd9'):
            raise FormatError('incomplete JPEG or missing dimensions')
        return 'jpg', *dimensions
    raise FormatError('only PNG and JPEG image bytes are supported')


@dataclass(frozen=True)
class ImageAsset:
    entries: Mapping[str, bytes]
    shape: Tuple[ProtoField, ...]
    point_block: PointBlock
    resource: Tuple[ProtoField, ...]
    resource_wrapper: ProtoField
    image_size: Tuple[int, int]
    resource_id: str


def build_image_asset(data: bytes, *, document_id: str, page_id: str,
                      shape_container_id: str, point_container_id: str,
                      bbox, timestamp: int, shape_id=None, resource_id=None,
                      resource_container_id=None, revision_id=None, layer=0,
                      shape_template=()) -> ImageAsset:
    """Build a native editable image, resource record and two-corner point block.

    bbox=(left,top,right,bottom) is in native page coordinates. Shape f8 is an
    identity matrix because points are already page-space. f24 marks the image
    beneath other content, as in both truth images. Append shape to its shape
    ZIP, point_block to the named point container, resource_wrapper to resource
    PB; entries includes a standalone resource PB and the unmodified image.
    page_id is validated for integration but is not a native shape field.
    Optional shape_template preserves unknown fields from a native type19.
    """
    for value in (document_id, page_id, shape_container_id, point_container_id):
        _id(value)
    if not isinstance(timestamp, int) or not 0 <= timestamp < 2**63:
        raise FormatError('timestamp must be a nonnegative int64')
    if not isinstance(layer, int) or not 0 <= layer < 2**31:
        raise FormatError('layer must be a nonnegative int32')
    if len(bbox) != 4 or not all(math.isfinite(v) for v in bbox):
        raise FormatError('bbox requires four finite numbers')
    left, top, right, bottom = map(float, bbox)
    if right <= left or bottom <= top:
        raise FormatError('bbox must have positive width and height')
    ext, width, height = image_dimensions(data)
    sid = shape_id or str(uuid.uuid4())
    rid = _id(resource_id or str(uuid.uuid4()))
    rcid = _id(resource_container_id or str(uuid.uuid4()))
    revision = _id(revision_id or str(uuid.uuid4()))
    # PointBlock IDs have strict UUID validation in the container encoder.
    try:
        if str(uuid.UUID(sid)) != sid.lower():
            raise ValueError()
    except (ValueError, AttributeError):
        raise FormatError('shape_id must be a UUID') from None
    filename = hashlib.md5(data).hexdigest() + '.' + ext
    relative = '/' + filename
    local = '/data/user/0/com.onyx.galaxy.note/files/document/' + document_id + '/resource/data/' + filename
    resource = (_text(1, rid), _text(2, document_id), ProtoField(3, 0, timestamp),
                ProtoField(4, 0, timestamp), _text(8, relative), _text(11, rcid), _text(12, local))
    wrapper = ProtoField(1, 2, encode_protobuf(resource))
    metadata = dict(audioDuration=0, documentId=document_id, fromType=0,
                    localPath=local, ossUrl='', relativePath=relative,
                    revisionId=revision, status=0, title='', type=0, uniqueId=rid)
    rect = dict(bottom=bottom, empty=False, left=left, right=right, top=top)
    brush = dict(alphaFactor=1.0, brushShape=1, directionEnabled=True,
                 displayScale=1.0, dpi=320.0, maxPressure=32767.0,
                 pressureSensitivity=0.375, smoothLevel=0.2, velocityAmplifier=0.0,
                 velocityIgnoreThreshold=0.0, velocityLowerBound=0.0,
                 velocitySensitivity=1.0, velocityUpperBound=0.0)
    replacements = {1: _text(1, sid), 2: ProtoField(2, 0, timestamp),
                    3: ProtoField(3, 0, timestamp),
                    4: ProtoField(4, 0, (1 << 64) - 16777216),
                    5: ProtoField(5, 5, struct.pack('<f', 1.0)),
                    6: ProtoField(6, 0, layer), 7: ProtoField(7, 2, _json(rect)),
                    8: ProtoField(8, 2, _json(dict(isEmpty=False, values=[1.,0.,0.,0.,1.,0.,0.,0.,1.]))),
                    11: ProtoField(11, 2, _json(brush)), 12: ProtoField(12, 0, 19),
                    14: ProtoField(14, 2, _json(metadata)), 16: _text(16, point_container_id),
                    18: _text(18, shape_container_id),
                    24: ProtoField(24, 2, _json({'a': {'KEY_BOTTOM': True}, 'repo': {'KEY_BOTTOM': True}}))}
    shape = _replace(shape_template, replacements)
    block = PointBlock(sid, (Point.from_values(0, left, top, 0),
                            Point.from_values(0, right, bottom, 0)), 0)
    entries = {f'{document_id}/resource/data/{filename}': bytes(data),
               f'{document_id}/resource/pb/{rcid}#{timestamp}': encode_protobuf((wrapper,))}
    return ImageAsset(entries, shape, block, resource, wrapper, (width, height), rid)


def parse_resource_records(data: bytes):
    """Return ordered resource field tuples, rejecting non-resource wrapper fields."""
    result = []
    for f in parse_protobuf(data):
        if f.number != 1 or f.wire_type != 2:
            raise FormatError('resource wrapper must contain repeated wire2 field1')
        result.append(parse_protobuf(f.value))
    return tuple(result)


def svg_dimensions(data: bytes):
    """Read SVG width/height/viewBox metadata without modifying SVG content."""
    if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise FormatError('SVG declarations/entities not accepted')
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise FormatError('invalid SVG XML') from exc
    if root.tag.rsplit('}', 1)[-1] != 'svg':
        raise FormatError('not an SVG root')
    return {name: root.attrib[name] for name in ('width', 'height', 'viewBox') if name in root.attrib}


def build_pdf_background(pdf: bytes, *, document_id: str, filename: str,
                         page_index: int, page_xref: int, generation=0):
    """Return original-PDF archive entry and virtual/page field replacements.

    page_xref is the actual PDF page object number (NOT page_index+1). Obtain it
    from a real PDF parser, e.g. PyMuPDF doc.page_xref(i), or reuse it from native
    pageReferenceId. No generic PDF parser or rasterizer exists in stdlib.
    Caller applies fields using apply_page_background and keeps its existing
    page geometry/order metadata. No stroke or image is rasterized here.
    """
    _id(document_id)
    _filename(filename)
    if not filename.lower().endswith('.pdf') or not pdf.startswith(b'%PDF-'):
        raise FormatError('expected original PDF bytes and .pdf filename')
    for n, label in ((page_index, 'page_index'), (page_xref, 'page_xref'), (generation, 'generation')):
        if not isinstance(n, int) or isinstance(n, bool) or n < 0:
            raise FormatError(label + ' must be a nonnegative integer')
    if not page_xref:
        raise FormatError('page_xref must be positive')
    fields = (_text(9, 'import_pdf'),
              _text(10, f'document/{document_id}/resource/content/{filename}'),
              ProtoField(11, 2, _json(dict(pageUUID='', pageReferenceId=f'pdf-{page_xref}-{generation}', pageIndex=page_index))))
    return {f'{document_id}/resource/content/{filename}': bytes(pdf)}, fields


def apply_page_background(page_fields, background_fields):
    """Replace only native page content fields9/10/11; retain other metadata."""
    replacements = {f.number: f for f in background_fields}
    if set(replacements) != {9, 10, 11} or any(f.wire_type != 2 for f in replacements.values()):
        raise FormatError('background needs wire2 fields 9, 10, 11')
    return _replace(page_fields, replacements)
