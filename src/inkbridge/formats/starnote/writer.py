"""StarNote (``.note``, Onyx Boox ``com.onyx.galaxy.note``) writer and verifier.

For reading ``.note`` archives into InkBridge's IR, see :mod:`reader`.

Layout produced (all integers and floats big-endian)::

    <doc>/note/pb/note_info                       document node
    <doc>/point/<page>/<page>#<group>#points      external point containers
    <doc>/shape/<page>#<container>#<ms>.zip       protobuf models, repeated field 1
    <doc>/virtual/page/pb/<id>                    page models
    <doc>/virtual/doc/pb/<doc>                    document model
    <doc>/template/json/<page>.template_json      page template
    <doc>/document/<doc>/template/json/...        duplicate copy
    <doc>/resource/content/background-*.pdf       PDF page backgrounds
    <doc>/resource/data/<hash>.png                embedded images
    <doc>/extra/pb/extra                          version record

Honest limits (also stated in the README capability matrix):

* The opaque fourth field of a point record is not understood.  The writer
  replays the code sequence of a verified native sample, so source pressure
  variation is lost.  ``pressure="experimental"`` is a guess, not a claim.
* Stroke sample timing is synthesised at 10 ms intervals; original pen speed and
  audio synchronisation are not retained.
* Ink is always type 2 and images are always type 19; source brush-specific
  rendering and highlighter blending are not reproduced.
* Images are placed on layer 0 and ink on layer 1, so the original interleaved
  z-order is not retained.
* PDF backgrounds keep visible vector and text content only; forms, annotations
  and links are not guaranteed, and original PDF byte identity is not preserved.
"""

from __future__ import annotations

import io
import json
import math
import struct
import time
import uuid
import zipfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from ...ir import NoteDocument, NotePage
from .assets import apply_page_background, build_image_asset, build_pdf_background
from .proto import (
    ProtoField,
    Point,
    PointBlock,
    PointContainer,
    encode_point_container,
    encode_protobuf,
    parse_point_container,
    parse_protobuf,
)
from .shell import Shell, load_shell
from .util import drop, jb, rect, setf, value

#: Long-edge target, matching the canvas size StarNote itself exports.
CANVAS_LONG_EDGE = 2970.0
#: A4 portrait canvas used by ``page_mode="a4-fit"``.
A4_PORTRAIT = (2100.0, 2970.0)

WARNINGS = (
    "PDF backgrounds retain vector content through pypdf imposition; original "
    "images are embedded byte-for-byte. Interactive annotations, forms and links "
    "are not guaranteed.",
    "Stroke sample timing is synthesised at 10 ms intervals; original pen speed and "
    "audio synchronisation are not retained.",
)


class StarNoteWriteError(ValueError):
    """The document cannot be represented as a StarNote archive."""


def _background(page: NotePage, document: NoteDocument, doc_id: str,
                width: float, height: float):
    """Native one-page PDF background plus the page-field replacements for it.

    Aspect-fits the source PDF page into the source canvas first, then into the
    destination rectangle, so a template/PDF aspect mismatch still aligns.
    """
    from pypdf import PdfReader

    from ...pdf_utils import colored_blank_pdf, impose_pdf_pages

    if not page.pdf_bg:
        if tuple(page.bg_rgb) == (1.0, 1.0, 1.0):
            return {}, ()
        fitted = colored_blank_pdf(width, height, page.bg_rgb)
        result = PdfReader(io.BytesIO(fitted))
        reference = result.pages[0].indirect_reference
        return build_pdf_background(
            fitted, document_id=doc_id,
            filename=f"background-{uuid.uuid4().hex}.pdf", page_index=0,
            page_xref=reference.idnum, generation=reference.generation)

    raw = document.pdf_attachments.get(page.pdf_bg.pdf_id)
    if raw is None:
        raise StarNoteWriteError(f"PDF background {page.pdf_bg.pdf_id!r} is not in pdf_attachments")
    index = page.pdf_bg.page_index
    if not 0 <= index < len(PdfReader(io.BytesIO(raw)).pages):
        raise StarNoteWriteError(f"PDF background page index out of bounds: {index}")

    source_fitted = impose_pdf_pages(raw, [(index, page.width, page.height, page.bg_rgb)])
    fitted = impose_pdf_pages(source_fitted, [(0, width, height, page.bg_rgb)])
    result = PdfReader(io.BytesIO(fitted))
    reference = result.pages[0].indirect_reference
    return build_pdf_background(
        fitted, document_id=doc_id,
        filename=f"background-{uuid.uuid4().hex}.pdf", page_index=0,
        page_xref=reference.idnum, generation=reference.generation)


def _image_model(data: bytes, *, doc_id: str, page_id: str, container: str,
                 group: str, bbox: Tuple[float, float, float, float],
                 angle: float, now: int):
    """Native two-corner image model, plus centre rotation in page coordinates."""
    asset = build_image_asset(
        data, document_id=doc_id, page_id=page_id, shape_container_id=container,
        point_container_id=group, bbox=bbox, timestamp=now, layer=0)
    shape = asset.shape
    if not math.isfinite(angle):
        raise StarNoteWriteError("non-finite image rotation")
    if angle:
        left, top, right, bottom = bbox
        cx, cy = (left + right) / 2, (top + bottom) / 2
        cos, sin = math.cos(angle), math.sin(angle)
        tx, ty = cx - cos * cx + sin * cy, cy - sin * cx - cos * cy
        shape = setf(shape, 8, 2, jb(dict(isEmpty=False,
                                          values=[cos, -sin, tx, sin, cos, ty, 0.0, 0.0, 1.0])))
        corners = [(cos * x - sin * y + tx, sin * x + cos * y + ty)
                   for x, y in [(left, top), (right, top), (right, bottom), (left, bottom)]]
        shape = setf(shape, 7, 2, jb(dict(
            left=min(x for x, _ in corners), right=max(x for x, _ in corners),
            top=min(y for _, y in corners), bottom=max(y for _, y in corners),
            empty=False)))
    return asset, shape


def _verify_entries(entries: Dict[str, bytes], doc_id: str,
                    expected: List[dict]) -> int:
    """Structural self-check over in-memory entries; raises on any inconsistency."""
    note_info = entries[f"{doc_id}/note/pb/note_info"]
    node = parse_protobuf(parse_protobuf(note_info)[0].value)
    listed = json.loads(value(node, 20))["pageNameList"]
    if listed != [d["page_id"] for d in expected]:
        raise StarNoteWriteError("note_info page list does not match written pages")

    page_blob = next(v for k, v in entries.items() if "/virtual/page/pb/" in k)
    models = [parse_protobuf(f.value) for f in parse_protobuf(page_blob)]
    if len(models) != len(expected):
        raise StarNoteWriteError("page model count does not match page count")

    for model, detail in zip(models, expected):
        if value(model, 1) != detail["page_id"].encode():
            raise StarNoteWriteError("page model id does not match note_info")
        if value(model, 5, 0):
            raise StarNoteWriteError("written page is flagged deleted")

    for name, data in entries.items():
        if not name.endswith("#points"):
            continue
        page_id = name.split("/")[-1].split("#")[0]
        container = parse_point_container(data)
        if container.header != b"\0\0\0\1" + page_id.encode() + b"    " + \
                name.split("#")[-2].encode():
            raise StarNoteWriteError(f"point container header mismatch: {name}")
        shape_names = [k for k in entries if k.endswith(".zip") and f"/{page_id}#" in k]
        model_ids = set()
        for shape_name in shape_names:
            with zipfile.ZipFile(io.BytesIO(entries[shape_name])) as z:
                for member in z.namelist():
                    for f in parse_protobuf(z.read(member)):
                        if f.number == 1:
                            model = parse_protobuf(f.value)
                            model_ids.add(value(model, 1).decode())
        for block in container.blocks:
            if block.uuid not in model_ids:
                raise StarNoteWriteError(f"point block {block.uuid} has no shape model")
            stamps = [p.elapsed for p in block.points]
            if stamps != sorted(stamps):
                raise StarNoteWriteError(f"point timestamps not monotonic in {block.uuid}")
            if block.duration < stamps[-1]:
                raise StarNoteWriteError(f"block duration shorter than its last point: {block.uuid}")

    for detail in expected:
        if detail["pdf_background"]:
            if not any(k.startswith(f'{doc_id}/resource/content/background-')
                       and k.endswith(".pdf") for k in entries):
                raise StarNoteWriteError("pdf background path recorded but no PDF entry written")
    return len(expected)


def _encode_f4_pressure(pressure: float, *, tilt_x: int = 0, tilt_y: int = 15) -> int:
    """Pack StarNote's big-endian ``>bbH`` point f4 field: (int8 tilt_x, int8 tilt_y, uint16 pressure)."""
    p_clamped = max(0.0, min(1.0, float(pressure)))
    p16 = max(1, min(32765, round(p_clamped * 32765))) | 1
    return struct.unpack(">I", struct.pack(">bbH", tilt_x, tilt_y, p16))[0]


def write_starnote(
    doc: NoteDocument,
    out_path: Path,
    *,
    title: Optional[str] = None,
    page_mode: str = "source",
    pressure: str = "native",
    shell_path: Optional[Path] = None,
    refuse_overwrite: bool = False,
) -> dict:
    """Write ``doc`` as a StarNote ``.note`` archive.

    Args:
        doc: unified IR document.
        out_path: destination archive.
        title: embedded title; defaults to ``doc.title``.
        page_mode: ``"source"`` keeps the source aspect ratio (long edge 2970),
            ``"a4-fit"`` centres into a 2970x2100 A4 canvas.
        pressure: ``"native"`` (default) packs real 15-bit pressure into
            StarNote's ``>bbH`` f4 field (tilt_x, tilt_y, pressure); ``"truth"``
            replays the bundled shell sequence; ``"experimental"`` is an alias
            for ``"native"``.
        shell_path: alternative shell archive (see :mod:`shell`).
        refuse_overwrite: raise :class:`FileExistsError` instead of replacing.

    Returns:
        A report dict with page/stroke/point/image counts and warnings.
    """
    if page_mode not in ("source", "a4-fit"):
        raise StarNoteWriteError(f"unknown page_mode: {page_mode}")
    if pressure not in ("native", "truth", "experimental"):
        raise StarNoteWriteError(f"unknown pressure mode: {pressure}")
    if not doc.pages:
        raise StarNoteWriteError("document has no pages")

    out_path = Path(out_path)
    if refuse_overwrite and out_path.exists():
        raise FileExistsError(f"output already exists: {out_path}")

    shell: Shell = load_shell(shell_path)
    doc_id = str(uuid.uuid4())
    now = int(time.time() * 1000)
    embedded_title = title or doc.title or f"StarNote ink {now}"

    entries: Dict[str, bytes] = {}
    pages: List = []
    details: List[dict] = []
    page_info: Dict[str, dict] = {}

    for number, source in enumerate(doc.pages, 1):
        if not all(math.isfinite(v) and v > 0 for v in (source.width, source.height)):
            raise StarNoteWriteError(f"invalid page size on page {source.page_number}")

        page_id = uuid.uuid4().hex
        if page_mode == "a4-fit":
            width, height = A4_PORTRAIT
            scale = min(width / source.width, height / source.height)
            dx, dy = (width - source.width * scale) / 2, (height - source.height * scale) / 2
        else:
            scale = CANVAS_LONG_EDGE / max(source.width, source.height)
            width, height = source.width * scale, source.height * scale
            dx = dy = 0.0

        box = rect(width, height)
        page = drop(shell.page_template, 5)
        for field, wire, val in [
            (1, 2, page_id.encode()), (2, 0, now), (3, 0, now),
            (4, 5, struct.pack("<f", number)), (6, 2, jb(box)),
            (7, 2, jb(box)), (8, 2, jb(box)), (9, 2, b"geo_layout"),
            (10, 2, f"document/{doc_id}/template/json/{page_id}.template_json".encode()),
            (11, 2, b"11000"), (12, 2, b"11000"),
        ]:
            page = setf(page, field, wire, val)

        background_entries, background_fields = _background(
            source, doc, doc_id, width, height)
        if background_fields:
            page = apply_page_background(page, background_fields)
        entries.update(background_entries)

        pages.append(ProtoField(1, 2, encode_protobuf(page)))
        entries[f"{doc_id}/template/json/{page_id}.template_json"] = shell.template
        entries[f"{doc_id}/document/{doc_id}/template/json/{page_id}.template_json"] = shell.template

        page_info[page_id] = dict(
            colorTheme=0, currentLayerId=0, height=height, width=width,
            isEmpty=not bool(source.strokes or source.images or source.pdf_bg or source.bg_image),
            lastModifyTime=now,
            layerList=[dict(id=0, lock=False, opacity=1.0, show=True, status=0, updatedAt=now)],
            nextLayerId=1, pageRectFWithMargin=box)

        group, container = str(uuid.uuid4()), str(uuid.uuid4())
        blocks: List[PointBlock] = []
        shapes: List[ProtoField] = []
        stats = dict(source_page=source.page_number, page_id=page_id,
                     width=width, height=height, scale=scale, offset=[dx, dy],
                     strokes=0, points=0, images=0,
                     pdf_background=bool(source.pdf_bg), bg_image=bool(source.bg_image),
                     image_details=[])

        source_images = ([source.bg_image] if source.bg_image else []) + \
            sorted(source.images, key=lambda image: image.z_order)
        for image in source_images:
            if not image.data:
                continue
            bbox = (image.x * scale + dx, image.y * scale + dy,
                    (image.x + image.w) * scale + dx, (image.y + image.h) * scale + dy)
            asset, image_shape = _image_model(
                image.data, doc_id=doc_id, page_id=page_id, container=container,
                group=group, bbox=bbox, angle=image.angle_rad, now=now)
            entries.update(asset.entries)
            blocks.append(asset.point_block)
            shapes.append(ProtoField(1, 2, encode_protobuf(image_shape)))
            stats["images"] += 1
            stats["image_details"].append(dict(
                source_filename=image.filename, bbox=list(bbox),
                angle_rad=image.angle_rad, z_order=image.z_order,
                resource_id=asset.resource_id, bytes=len(image.data)))

        for stroke in source.strokes:
            if not stroke.points:
                continue
            stroke_id = str(uuid.uuid4())
            points: List[Point] = []
            for i, point in enumerate(stroke.points):
                if not all(math.isfinite(v) for v in (point.x, point.y, point.pressure)):
                    raise StarNoteWriteError(f"non-finite stroke point on page {source.page_number}")
                if pressure == "truth":
                    count = len(shell.truth.points)
                    code = shell.truth.points[min(count - 1, i * count // len(stroke.points))].f4
                else:
                    code = _encode_f4_pressure(point.pressure)
                points.append(Point.from_values(
                    i * 10, point.x * scale + dx, point.y * scale + dy, code))

            blocks.append(PointBlock(stroke_id, tuple(points), len(points) * 10))
            xs, ys = [p.x for p in points], [p.y for p in points]
            rgba = [round(max(0.0, min(1.0, c)) * 255) for c in stroke.rgba]
            argb32 = (rgba[3] << 24) | (rgba[0] << 16) | (rgba[1] << 8) | rgba[2]
            signed_argb = argb32 if argb32 < 2 ** 31 else argb32 - 2 ** 32
            stroke_width = stroke.width * scale
            if not math.isfinite(stroke_width) or stroke_width <= 0:
                raise StarNoteWriteError(f"invalid stroke width on page {source.page_number}")

            # Device-verified StarNote pen types: 5 = pressure fountain pen, 2 = ballpoint.
            shape_kind = 5 if stroke.pen_type == "fountain" else 2
            model = drop(shell.pen, 6, 15, 25)
            for field, wire, val in [
                (1, 2, stroke_id.encode()), (2, 0, now), (3, 0, now),
                (4, 0, signed_argb & ((1 << 64) - 1)),
                (5, 5, struct.pack("<f", stroke_width)),
                (7, 2, jb(dict(bottom=max(ys), empty=False, left=min(xs),
                               right=max(xs), top=min(ys)))),
                (8, 2, jb(dict(isEmpty=False, values=[1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0]))),
                (12, 0, shape_kind), (16, 2, group.encode()), (18, 2, container.encode()),
            ]:
                model = setf(model, field, wire, val)
            shapes.append(ProtoField(1, 2, encode_protobuf(model)))
            stats["strokes"] += 1
            stats["points"] += len(points)

        if shapes:
            header = b"\0\0\0\1" + page_id.encode() + b"    " + group.encode()
            entries[f"{doc_id}/point/{page_id}/{page_id}#{group}#points"] = \
                encode_point_container(PointContainer(header, tuple(blocks)),
                                       preserve_layout=False)
            member = f"{page_id}#{container}#{now}"
            buffer = io.BytesIO()
            with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr(member, encode_protobuf(shapes))
            entries[f"{doc_id}/shape/{member}.zip"] = buffer.getvalue()

        details.append(stats)

    page_ids = [d["page_id"] for d in details]
    first = details[0]

    main = drop(shell.main, 4)   # standalone document: no stale parent folder node
    for field, wire, val in [
        (1, 2, doc_id.encode()), (2, 0, now), (3, 0, now),
        (6, 2, embedded_title.encode()),
        (12, 2, jb(dict(canvasExpandType="DEFAULT",
                        defaultPageRect=rect(first["width"], first["height"]),
                        pageInfoMap=page_info))),
        (13, 2, jb(dict(docBKGround=dict(height=first["height"], width=first["width"],
                                         isCloud=False, isGlobal=False, isVisible=False,
                                         resIndex=0, type=0),
                        isUseDocBKGround=False, pageBKGroundMap={}))),
        (16, 0, 5),
        (20, 2, jb(dict(pageNameList=page_ids))), (21, 2, jb(dict(pageNameList=[]))),
        (29, 2, str(uuid.uuid4()).encode()), (44, 2, jb(dict(pageNameList=[]))),
    ]:
        main = setf(main, field, wire, val)

    entries[f"{doc_id}/note/pb/note_info"] = encode_protobuf(
        (ProtoField(1, 2, encode_protobuf(main)),))
    entries[f"{doc_id}/virtual/page/pb/{uuid.uuid4()}"] = encode_protobuf(pages)

    virtual_doc = json.loads(value(shell.virtual_doc, 9))
    first_page = parse_protobuf(pages[0].value)
    virtual_doc.update(
        contentRelativePath=value(first_page, 10).decode(),
        contentPageSize=rect(first["width"], first["height"]),
        contentType=value(first_page, 9).decode(),
        contentId=value(first_page, 11).decode(),
        contentPageId=value(first_page, 12).decode())
    model = shell.virtual_doc
    for field, wire, val in [
        (1, 2, uuid.uuid4().hex.encode()), (2, 0, now), (3, 0, now),
        (5, 5, struct.pack("<f", 0.7)), (6, 5, struct.pack("<f", 0.0)),
        (7, 5, struct.pack("<f", 0.0)), (8, 2, page_ids[0].encode()),
        (9, 2, jb(virtual_doc)),
    ]:
        model = setf(model, field, wire, val)
    entries[f"{doc_id}/virtual/doc/pb/{doc_id}"] = encode_protobuf(model)

    entries[f"{doc_id}/template/json/{doc_id}.template_json"] = shell.template
    entries[f"{doc_id}/document/{doc_id}/template/json/{doc_id}.template_json"] = shell.template
    entries[f"{doc_id}/extra/pb/extra"] = encode_protobuf((
        ProtoField(1, 0, 1), ProtoField(2, 0, 5707),
        ProtoField(3, 2, value(main, 39)), ProtoField(4, 2, doc_id.encode())))

    checked = _verify_entries(entries, doc_id, details)

    mode = "xb" if refuse_overwrite else "wb"
    with out_path.open(mode) as handle:
        with zipfile.ZipFile(handle, "w", zipfile.ZIP_DEFLATED) as z:
            for name, data in entries.items():
                z.writestr(name, data)

    with zipfile.ZipFile(out_path) as z:
        if z.testzip() is not None:
            raise StarNoteWriteError("written archive failed its CRC check")
        on_disk = {n: z.read(n) for n in z.namelist()}
    _verify_entries(on_disk, doc_id, details)

    size_bytes = out_path.stat().st_size
    return dict(
        output_bytes=size_bytes,
        size_mb=round(size_bytes / (1024 * 1024), 2),
        output_path=str(out_path),
        doc_id=doc_id,
        title=embedded_title,
        page_mode=page_mode,
        pressure_mode=pressure,
        # Summary keys follow the convention used by the other writers so the CLI
        # prints them without special-casing.
        pages=len(details),
        strokes=sum(d["strokes"] for d in details),
        points=sum(d["points"] for d in details),
        images=sum(d["images"] for d in details),
        pdf_bg_pages=sum(1 for d in details if d["pdf_background"]),
        page_details=details,
        warnings=list(WARNINGS),
        validation=dict(passed=True, pages_checked=checked),
    )


def verify_starnote(path: Path) -> dict:
    """Structurally verify an existing ``.note`` archive.

    Checks archive integrity, the note/document/page model chain, external point
    container headers and index coverage, and that every point block has a
    matching shape model.  Does not attempt to judge visual fidelity.
    """
    path = Path(path)
    problems: List[str] = []
    stats = dict(pages=0, deleted_pages=0, blocks=0, points=0, models=0,
                 deleted_models=0, images=0, layers=set())

    try:
        with zipfile.ZipFile(path) as z:
            if z.testzip() is not None:
                return dict(ok=False, verified=False, path=str(path),
                            problems=["archive failed CRC check"])
            entries = {i.filename: z.read(i) for i in z.infolist() if not i.is_dir()}
    except zipfile.BadZipFile as exc:
        return dict(ok=False, verified=False, path=str(path),
                    problems=[f"not a valid ZIP: {exc}"])

    note_info = next((n for n in entries if n.endswith("/note/pb/note_info")), None)
    if note_info is None:
        return dict(ok=False, verified=False, path=str(path),
                    problems=["no note/pb/note_info"])
    doc_id = note_info.split("/")[0]

    node = None
    for f in parse_protobuf(entries[note_info]):
        if f.number == 1:
            candidate = parse_protobuf(f.value)
            if value(candidate, 1) == doc_id.encode():
                node = candidate
                break
    if node is None:
        problems.append("note_info has no node matching the document id")
        return dict(ok=False, verified=False, path=str(path), problems=problems)

    listed = json.loads(value(node, 20, b'{"pageNameList":[]}'))["pageNameList"]
    page_blob = next((v for k, v in entries.items() if "/virtual/page/pb/" in k), None)
    all_models = [parse_protobuf(f.value) for f in parse_protobuf(page_blob)] if page_blob else []
    models = [m for m in all_models if not value(m, 5, 0)]
    stats["pages"] = len(models)
    stats["deleted_pages"] = len(all_models) - len(models)

    if len(listed) != len(models):
        problems.append(f"note_info lists {len(listed)} pages but {len(models)} live page models exist")
    model_ids = {value(m, 1).decode() for m in models if value(m, 1)}
    for page_id in listed:
        if page_id not in model_ids:
            problems.append(f"listed page {page_id} has no live page model")

    shape_model_ids = set()
    for name, data in entries.items():
        if not name.endswith(".zip"):
            continue
        if not (name.startswith(f"{doc_id}/shape/") or name.startswith(f"{doc_id}/document/{doc_id}/shape/")):
            continue
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for member in z.namelist():
                for f in parse_protobuf(z.read(member)):
                    if f.number != 1:
                        continue
                    model = parse_protobuf(f.value)
                    mid = value(model, 1)
                    if mid:
                        shape_model_ids.add(mid.decode())
                    if value(model, 15, 0):
                        stats["deleted_models"] += 1
                        continue
                    stats["models"] += 1
                    kind = value(model, 12)
                    layer = value(model, 6) or 0
                    if kind is not None:
                        stats["layers"].add((kind, layer))
                    if kind == 19:
                        stats["images"] += 1

    for name, data in entries.items():
        if not name.endswith("#points"):
            continue
        page_id = name.split("/")[-1].split("#")[0]
        try:
            container = parse_point_container(data)
        except Exception as exc:                     # noqa: BLE001 - report, never raise
            problems.append(f"{name}: {exc}")
            continue
        expected = b"\0\0\0\1" + page_id.encode() + b"    " + name.split("#")[-2].encode()
        if container.header != expected:
            problems.append(f"{name}: header does not match page/group id")
        for block in container.blocks:
            stats["blocks"] += 1
            stats["points"] += len(block.points)
            if block.uuid not in shape_model_ids:
                problems.append(f"{name}: block {block.uuid} has no shape model")
            stamps = [p.elapsed for p in block.points]
            if stamps != sorted(stamps):
                problems.append(f"{name}: block {block.uuid} timestamps are not monotonic")
            if block.duration < stamps[-1]:
                problems.append(f"{name}: block {block.uuid} duration shorter than last point")

    if stats["models"] > 0 and not any(k.endswith("#points") for k in entries):
        problems.append("archive contains shape models but no external point container")

    stats["layers"] = sorted(stats["layers"])
    return dict(ok=not problems, verified=not problems, path=str(path),
                problems=problems, **stats)
