"""StarNote (.note) adapter tests, built entirely from synthetic documents.

No private notebook is read, written or required.  Everything here constructs a
NoteDocument in memory, so the suite runs identically on any machine and in CI.
"""

from __future__ import annotations

import io
import json
import struct
import tempfile
import unittest
import zipfile
from pathlib import Path

from inkbridge import (
    ImageElement,
    NoteDocument,
    NotePage,
    PdfBackground,
    Stroke,
    StrokePoint,
    convert,
    verify_file,
)
from inkbridge.formats import (
    FORMAT_EXTENSIONS,
    detect_format,
    normalize_format,
    verify_document,
    write_document,
)
from inkbridge.formats.starnote import (
    read_starnote,
    verify_starnote,
    write_starnote,
)
from inkbridge.formats.starnote.proto import parse_point_container, parse_protobuf
from inkbridge.pdf_utils import TINY_WHITE_JPG

POINT_SIZE = 16
HEADER_SIZE = 76
INDEX_ENTRY = 44


def synthetic_document(pages: int = 2, strokes: int = 4) -> NoteDocument:
    """A small document with deterministic geometry and no external assets."""
    out_pages = []
    for p in range(pages):
        stroke_list = []
        for s in range(strokes):
            points = [
                StrokePoint(x=100.0 + 10 * i + 3 * s, y=200.0 + 7 * i + 5 * p,
                            pressure=0.60 + 0.05 * (i % 7))
                for i in range(12)
            ]
            stroke_list.append(
                Stroke(points=points, width=2.5,
                       rgba=(0.1, 0.2, 0.7, 1.0), pen_type="ballpoint")
            )
        out_pages.append(
            NotePage(page_number=p + 1, width=1400.0, height=2000.0,
                     strokes=stroke_list)
        )
    return NoteDocument(title="StarNote adapter test", pages=out_pages)


def point_containers(entries: dict) -> dict:
    return {n: parse_point_container(d) for n, d in entries.items()
            if n.endswith("#points")}


def shape_models(entries: dict) -> list:
    models = []
    for name, data in entries.items():
        if not name.endswith(".zip"):
            continue
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for member in z.namelist():
                for field in parse_protobuf(z.read(member)):
                    if field.number == 1:
                        models.append(parse_protobuf(field.value))
    return models


def read_entries(path: Path) -> dict:
    with zipfile.ZipFile(path) as z:
        return {i.filename: z.read(i) for i in z.infolist() if not i.is_dir()}


def field(fields, number, default=None):
    return next((f.value for f in fields if f.number == number), default)


class TestRegistration(unittest.TestCase):
    def test_extension_registered(self):
        self.assertEqual(FORMAT_EXTENSIONS["starnote"], ".note")

    def test_aliases(self):
        for alias in ("starnote", "note", "boox", "onyx", ".note", "StarNote"):
            self.assertEqual(normalize_format(alias), "starnote", alias)

    def test_detect_by_extension_and_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "probe.note"
            write_starnote(synthetic_document(pages=1, strokes=1), out)
            self.assertEqual(detect_format(out), "starnote")

            sniff = Path(tmp) / "renamed.bin"
            sniff.write_bytes(out.read_bytes())
            self.assertEqual(detect_format(sniff), "starnote")


class TestWriterBasics(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "doc.note"
        self.doc = synthetic_document(pages=2, strokes=3)
        self.report = write_starnote(self.doc, self.out)

    def tearDown(self):
        self.tmp.cleanup()

    def test_archive_is_a_zip(self):
        self.assertTrue(zipfile.is_zipfile(self.out))
        with zipfile.ZipFile(self.out) as z:
            self.assertIsNone(z.testzip())

    def test_counts_match_source(self):
        self.assertEqual(self.report["pages"], 2)
        self.assertEqual(self.report["strokes"], 6)
        self.assertEqual(self.report["points"], 6 * 12)
        self.assertEqual(self.report["images"], 0)

    def test_verify_passes(self):
        result = verify_starnote(self.out)
        self.assertTrue(result["ok"], result["problems"])
        self.assertEqual(result["pages"], 2)
        self.assertEqual(result["blocks"], 6)

    def test_verify_via_public_api(self):
        result = verify_document(self.out)
        self.assertTrue(result["ok"])

    def test_no_report_sidecar(self):
        # Other writers do not litter the output directory; neither should this one.
        self.assertEqual(sorted(p.name for p in Path(self.tmp.name).iterdir()),
                         ["doc.note"])


class TestPointContainerLayout(unittest.TestCase):
    """The details the upstream notes call out as easy to get wrong."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "doc.note"
        write_starnote(synthetic_document(pages=1, strokes=5), self.out)
        self.entries = read_entries(self.out)
        self.containers = point_containers(self.entries)

    def tearDown(self):
        self.tmp.cleanup()

    def test_single_container_per_page(self):
        self.assertEqual(len(self.containers), 1)
        self.assertTrue(next(iter(self.containers)).endswith("#points"))

    def test_header_layout(self):
        for name, container in self.containers.items():
            page_id = name.split("/")[-1].split("#")[0]
            group = name.split("#")[-2]
            self.assertEqual(container.header[:4], b"\0\0\0\1")
            self.assertEqual(container.header[4:36], page_id.encode())
            self.assertEqual(container.header[36:40], b"    ")
            self.assertEqual(container.header[40:], group.encode())
            self.assertEqual(len(container.header), HEADER_SIZE)

    def test_block_length_is_sixteen_n_plus_four(self):
        for container in self.containers.values():
            for block in container.blocks:
                self.assertEqual(block.length, POINT_SIZE * len(block.points) + 4)

    def test_timestamps_monotonic_and_duration_covers_them(self):
        for container in self.containers.values():
            for block in container.blocks:
                stamps = [p.elapsed for p in block.points]
                self.assertEqual(stamps, sorted(stamps))
                self.assertGreaterEqual(block.duration, stamps[-1])

    def test_index_covers_point_region_exactly(self):
        for name, container in self.containers.items():
            data = self.entries[name]
            index_start = struct.unpack(">I", data[-4:])[0]
            count = (len(data) - index_start - 4) // INDEX_ENTRY
            self.assertEqual(count, len(container.blocks))
            self.assertEqual(len(data) - index_start - 4, count * INDEX_ENTRY)

    def test_block_offsets_are_contiguous_from_header(self):
        for name, container in self.containers.items():
            data = self.entries[name]
            index_start = struct.unpack(">I", data[-4:])[0]
            expected = HEADER_SIZE
            for i, block in enumerate(container.blocks):
                offset, length = struct.unpack(
                    ">II", data[index_start + i * INDEX_ENTRY + 36:
                               index_start + i * INDEX_ENTRY + 44])
                self.assertEqual(offset, expected)
                self.assertEqual(length, block.length)
                expected += length
            self.assertEqual(expected, index_start)


class TestShapeModels(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name) / "doc.note"
        write_starnote(synthetic_document(pages=1, strokes=4), self.out)
        self.entries = read_entries(self.out)
        self.models = shape_models(self.entries)

    def tearDown(self):
        self.tmp.cleanup()

    def test_one_model_per_point_block(self):
        blocks = sum(len(c.blocks) for c in point_containers(self.entries).values())
        self.assertEqual(len(self.models), blocks)

    def test_outer_field_one_is_repeated(self):
        # A reader that keeps only the last occurrence would lose models; assert
        # at least one ZIP carries several.
        counts = []
        for name, data in self.entries.items():
            if not name.endswith(".zip"):
                continue
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                raw = z.read(z.namelist()[0])
            counts.append(sum(1 for f in parse_protobuf(raw) if f.number == 1))
        self.assertGreater(max(counts), 1)

    def test_stroke_models_are_type_two_on_ink_layer(self):
        for model in self.models:
            self.assertEqual(field(model, 12), 2)
            self.assertEqual(field(model, 6), 1)
            self.assertIsNone(field(model, 15))          # not flagged deleted

    def test_three_uuid_roles_are_distinct(self):
        containers = point_containers(self.entries)
        for model in self.models:
            stroke_id = field(model, 1).decode()
            group = field(model, 16).decode()
            container = field(model, 18).decode()
            self.assertNotEqual(stroke_id, group)
            self.assertNotEqual(stroke_id, container)
            self.assertNotEqual(group, container)

    def test_stroke_ids_match_index_entries(self):
        containers = point_containers(self.entries)
        block_ids = {b.uuid for c in containers.values() for b in c.blocks}
        model_ids = {field(m, 1).decode() for m in self.models}
        self.assertEqual(block_ids, model_ids)

    def test_group_id_matches_container_header(self):
        containers = point_containers(self.entries)
        groups = set()
        for name in containers:
            groups.add(name.split("#")[-2])
        for model in self.models:
            self.assertIn(field(model, 16).decode(), groups)


class TestImagesAndBackground(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_image_written_as_type_nineteen_on_image_layer(self):
        page = NotePage(page_number=1, width=1000.0, height=1400.0, strokes=[])
        page.images.append(ImageElement(filename="dot.jpg", data=TINY_WHITE_JPG,
                                        x=100.0, y=150.0, w=120.0, h=90.0,
                                        angle_rad=0.0, z_order=0))
        out = Path(self.tmp.name) / "img.note"
        report = write_starnote(NoteDocument(title="img", pages=[page]), out)
        self.assertEqual(report["images"], 1)

        entries = read_entries(out)
        models = shape_models(entries)
        image_models = [m for m in models if field(m, 12) == 19]
        self.assertEqual(len(image_models), 1)
        self.assertEqual(field(image_models[0], 6), 0)
        self.assertTrue(any("/resource/data/" in n for n in entries))
        self.assertTrue(verify_starnote(out)["ok"])

    def test_pdf_background_recorded(self):
        from inkbridge.pdf_utils import colored_blank_pdf

        pdf = colored_blank_pdf(1000, 1400, (0.97, 0.97, 0.94))
        doc = NoteDocument(title="pdf", pages=[
            NotePage(page_number=1, width=1000.0, height=1400.0, strokes=[],
                     pdf_bg=PdfBackground(pdf_id="src", page_index=0))
        ])
        doc.pdf_attachments["src"] = pdf
        out = Path(self.tmp.name) / "pdf.note"
        report = write_starnote(doc, out)
        self.assertEqual(report["pdf_bg_pages"], 1)
        entries = read_entries(out)
        pdfs = [n for n in entries if n.startswith(("18", )) is False and n.endswith(".pdf")]
        self.assertTrue(pdfs or any(n.endswith(".pdf") for n in entries))
        page_blob = next(v for k, v in entries.items() if "/virtual/page/pb/" in k)
        model = parse_protobuf(parse_protobuf(page_blob)[0].value)
        self.assertEqual(field(model, 9), b"import_pdf")
        meta = json.loads(field(model, 11))
        self.assertIn("pageReferenceId", meta)
        self.assertTrue(meta["pageReferenceId"].startswith("pdf-"))


class TestPageModes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def _page_size(self, path: Path):
        entries = read_entries(path)
        blob = next(v for k, v in entries.items() if "/virtual/page/pb/" in k)
        model = parse_protobuf(parse_protobuf(blob)[0].value)
        rect = json.loads(field(model, 6))
        return rect["right"] - rect["left"], rect["bottom"] - rect["top"]

    def test_source_mode_keeps_aspect_and_long_edge(self):
        out = Path(self.tmp.name) / "src.note"
        write_starnote(synthetic_document(pages=1, strokes=1), out)
        width, height = self._page_size(out)
        self.assertAlmostEqual(max(width, height), 2970.0, places=2)
        self.assertAlmostEqual(width / height, 1400.0 / 2000.0, places=3)

    def test_a4_fit_uses_portrait_canvas(self):
        out = Path(self.tmp.name) / "a4.note"
        write_starnote(synthetic_document(pages=1, strokes=1), out, page_mode="a4-fit")
        width, height = self._page_size(out)
        self.assertAlmostEqual(width, 2100.0, places=2)
        self.assertAlmostEqual(height, 2970.0, places=2)

    def test_rejects_unknown_page_mode(self):
        with self.assertRaises(ValueError):
            write_starnote(synthetic_document(pages=1, strokes=1),
                           Path(self.tmp.name) / "x.note", page_mode="letter")


class TestGuards(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_empty_document_rejected(self):
        with self.assertRaises(ValueError):
            write_starnote(NoteDocument(title="empty", pages=[]),
                           Path(self.tmp.name) / "e.note")

    def test_refuse_overwrite(self):
        out = Path(self.tmp.name) / "o.note"
        write_starnote(synthetic_document(pages=1, strokes=1), out)
        with self.assertRaises(FileExistsError):
            write_starnote(synthetic_document(pages=1, strokes=1), out,
                           refuse_overwrite=True)

    def test_verify_reports_broken_index(self):
        out = Path(self.tmp.name) / "broken.note"
        write_starnote(synthetic_document(pages=1, strokes=2), out)
        entries = read_entries(out)
        name = next(n for n in entries if n.endswith("#points"))
        data = bytearray(entries[name])
        index_start = struct.unpack(">I", data[-4:])[0]
        # Point the first index entry at a bogus offset.
        struct.pack_into(">I", data, index_start + 36, len(data) + 4096)
        entries[name] = bytes(data)
        broken = Path(self.tmp.name) / "broken2.note"
        with zipfile.ZipFile(broken, "w", zipfile.ZIP_DEFLATED) as z:
            for k, v in entries.items():
                z.writestr(k, v)
        result = verify_starnote(broken)
        self.assertFalse(result["ok"])
        self.assertTrue(result["problems"])


class TestReadStub(unittest.TestCase):
    def test_read_raises_not_implemented_with_guidance(self):
        with self.assertRaises(NotImplementedError) as ctx:
            read_starnote(Path("whatever.note"))
        message = str(ctx.exception)
        self.assertIn("not implemented", message.lower())
        self.assertIn("write-only", message.lower())


class TestPublicApi(unittest.TestCase):
    """Exercise the adapter through inkbridge.convert(), not just directly."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_write_document_dispatch(self):
        out = Path(self.tmp.name) / "api.note"
        stats = write_document(synthetic_document(pages=1, strokes=2), out,
                               target_format="starnote")
        self.assertEqual(stats["strokes"], 2)
        self.assertEqual(stats["pages"], 1)
        self.assertIn("size_mb", stats)

    def test_verify_file_recognises_note(self):
        out = Path(self.tmp.name) / "v.note"
        write_starnote(synthetic_document(pages=1, strokes=2), out)
        result = verify_file(str(out))
        self.assertTrue(result["ok"])

    def test_convert_roundtrip_through_goodnotes_is_rejected_symmetrically(self):
        # Reading .note is not implemented, so a .note source must fail clearly
        # rather than produce something subtly wrong.
        out = Path(self.tmp.name) / "c.note"
        write_starnote(synthetic_document(pages=1, strokes=1), out)
        with self.assertRaises(NotImplementedError):
            convert(out, "goodnotes", str(Path(self.tmp.name) / "back.goodnotes"))


if __name__ == "__main__":
    unittest.main()
