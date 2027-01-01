"""Synthetic OneNote kits. No private notes, Office account or existing pages."""
from __future__ import annotations

import base64
import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree as ET
import zipfile

from inkbridge import (ImageElement, NoteDocument, NotePage, PdfBackground, Stroke, StrokePoint,
                       convert, inspect_file, verify_file)
from inkbridge.cli import main
from inkbridge.formats.onenote import MANIFEST, NS, isf, write_onenote
from inkbridge.formats.starnote import write_starnote
from inkbridge.pdf_utils import colored_blank_pdf, TINY_WHITE_JPG


def example():
    pen = Stroke([StrokePoint(-20, 30, 0.1), StrokePoint(400, 200, 0.9)], 4, (1, 0, 0, 1))
    mark = Stroke([StrokePoint(40, 45, 0.4)], 13, (0, 0, 1, 0.5), "highlighter")
    return NoteDocument("中文 <test> & title", [
        NotePage(1, 700, 1000, strokes=[pen, mark]),
        NotePage(2, 1000, 700, strokes=[pen]),
    ], source_format="starnote")


class TestISF(unittest.TestCase):
    def test_ink_channels_styles_and_dot(self):
        strokes = example().pages[0].strokes
        encoded = isf.encode(strokes, 72 / 2540, -20, 30)
        first, second = isf.decode(encoded)
        self.assertEqual(first[0][isf.COLOR], 255)
        self.assertEqual(first[0][isf.WIDTH], 4)
        self.assertEqual(first[1:], ((0, 420), (0, 170), (102, 921)))
        self.assertEqual(second[0][isf.ROP], 9)
        self.assertEqual(second[0][isf.TRANSPARENCY], 127)
        self.assertEqual(second[1:], ((60,), (15,), (409,)))

    def test_wide_and_negative_channels(self):
        stroke = example().pages[0].strokes[0]
        ink = isf.encode([stroke], 100 * 72 / 2540, 0, 0)
        self.assertEqual(next(isf.decode(ink))[1], (-2000, 40000))
        for bad in (ink[:-1], ink + b"X", b"\0\x80\x80\x80\x80\x80"):
            with self.assertRaises(ValueError):
                list(isf.decode(bad))

    def test_wire_format(self):
        # ISF v0, single drawing block, normal-pressure descriptor, two
        # signed 16-bit samples per channel. This fixture does not call decode().
        s = Stroke([StrokePoint(0, 0, 0), StrokePoint(3, 5, 1)], 1, (0, 0, 0, 1))
        expected = bytes.fromhex("00 1f 03 08 48 10 44 00 45 01 46 01 05 01 38 "
                                 "0a 10 02 10 0000 0003 10 0000 0005 10 0000 03ff")
        self.assertEqual(isf.encode([s], 72 / 2540, 0, 0), expected)


class TestOneNote(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.src = self.root / "测试.note"
        self.out = self.root / "测试.onenote.zip"
        write_starnote(example(), self.src)

    def test_starnote_selection_and_inspection(self):
        orig = self.src.read_bytes()
        r = convert(self.src, "OneNote", pages=[2], title="A&B")
        self.assertEqual(Path(r["output_path"]), self.out.resolve())
        self.assertEqual(r["verify"]["scope"], "package")
        self.assertTrue(r["stats"]["needs_windows_import"])
        self.assertEqual(self.src.read_bytes(), orig)
        info = inspect_file(self.out)
        self.assertEqual((info["title"], info["pages"], info["strokes"]), ("A&B", 1, 1))
        with zipfile.ZipFile(self.out) as z:
            row = json.loads(z.read(MANIFEST))["pages"][0]
            self.assertEqual(row["source_page"], 2)
            root = ET.fromstring(z.read(row["file"]))
            self.assertNotIn("ID", root.attrib)
            ink = root.find(f"{{{NS}}}InkDrawing")
            self.assertIsNotNone(ink)
            data = base64.b64decode(ink.findtext(f"{{{NS}}}Data"))
            self.assertEqual(len(list(isf.decode(data))), 1)
            self.assertEqual(len(root.findall(f"{{{NS}}}Image")), 0)

    def test_non_destructive_and_no_fake_one(self):
        for target in (self.src, self.root / "bad.onepkg"):
            with self.assertRaises(ValueError):
                convert(self.src, "onenote", target)
        if os.name != "nt":
            with self.assertRaisesRegex(ValueError, "Windows desktop OneNote"):
                convert(self.src, "onenote", self.root / "bad.one")
            self.assertFalse((self.root / "bad.one").exists())
        with self.assertRaises(ValueError):
            convert(self.src, "onenote", pages=[1, 99])
        self.out.write_bytes(b"existing")
        with self.assertRaises(FileExistsError):
            convert(self.src, "onenote")
        self.assertEqual(self.out.read_bytes(), b"existing")

    def test_onenote_bidirectional_with_all_formats(self):
        from inkbridge.formats import FORMAT_EXTENSIONS, read_document, write_document
        # All 4 other formats -> OneNote (both split & single) -> back to all 4 formats
        for src_fmt in ("hinote", "goodnotes", "notein", "starnote"):
            seed = self.root / f"seed_{src_fmt}{FORMAT_EXTENSIONS[src_fmt]}"
            write_document(example(), seed, target_format=src_fmt)
            kit = self.root / f"from_{src_fmt}.onenote.zip"
            res = convert(seed, "onenote", kit, onenote_options={"layout": "single"})
            self.assertTrue(res["ok"])
            self.assertTrue(res["verify"]["ok"])
            self.assertEqual(res["stats"]["pages"], 2)
            self.assertEqual(res["stats"]["strokes"], 3)

            # Read back via public API
            doc_back = read_document(kit, fmt="onenote")
            self.assertEqual(len(doc_back.pages), 2)
            self.assertEqual(sum(len(p.strokes) for p in doc_back.pages), 3)

            # Convert OneNote kit back to original format
            back_path = self.root / f"back_{src_fmt}{FORMAT_EXTENSIONS[src_fmt]}"
            res2 = convert(kit, src_fmt, back_path, verify=True)
            self.assertTrue(res2["ok"])
            self.assertTrue(res2["verify"]["ok"])
            self.assertEqual(res2["stats"]["pages"], 2)
            self.assertEqual(res2["stats"]["strokes"], 3)

        # Standalone OneNote Page XML import
        kit_split = self.root / "split.onenote.zip"
        convert(self.src, "onenote", kit_split, onenote_options={"layout": "split"})
        with zipfile.ZipFile(kit_split) as z:
            xml_path = self.root / "page1.xml"
            xml_path.write_bytes(z.read("pages/000001.xml"))
        out_gn = self.root / "from_xml.goodnotes"
        res_xml = convert(xml_path, "goodnotes", out_gn, verify=True)
        self.assertTrue(res_xml["ok"])
        self.assertEqual(res_xml["source_format"], "onenote")
        self.assertEqual(res_xml["stats"]["strokes"], 2)

    def test_tampered_kits(self):
        convert(self.src, "onenote")
        for changed in ("pages/000001.xml", "Import.cmd", MANIFEST):
            bad = self.root / "bad.onenote.zip"
            with zipfile.ZipFile(self.out) as z, zipfile.ZipFile(bad, "w") as dest:
                for name in z.namelist():
                    raw = z.read(name)
                    if name == changed:
                        if name == MANIFEST:
                            m = json.loads(raw)
                            m["pages"][0]["points"] += 1
                            raw = json.dumps(m).encode()
                        else:
                            raw += b"!"
                    dest.writestr(name, raw)
            with self.assertRaises(ValueError):
                verify_file(bad)

    def test_failed_verify_does_not_publish(self):
        with patch("inkbridge.formats.onenote.verify_onenote", side_effect=ValueError):
            with self.assertRaises(ValueError):
                convert(self.src, "onenote")
        self.assertFalse(self.out.exists())

    def test_batch_skips_resource_forks_and_converts_all_formats(self):
        from inkbridge.formats.goodnotes import write_goodnotes
        (self.root / "._wrong.note").write_bytes(b"ignored")
        write_goodnotes(example(), self.root / "other.goodnotes")
        path = self.root / "nested"
        path.mkdir()
        (path / "test.note").write_bytes(self.src.read_bytes())
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = main(["batch", str(self.root), "--to", "onenote", "-o", str(self.root / "out"),
                         "-r", "--json"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue())["succeeded"], 3)
        self.assertTrue(verify_file(self.root / "out/nested/test.onenote.zip")["ok"])
        self.assertTrue(verify_file(self.root / "out/other.onenote.zip")["ok"])

    @unittest.skipUnless(importlib.util.find_spec("pypdfium2") and importlib.util.find_spec("PIL"),
                         "requires inkbridge[onenote]")
    def test_pdf_background_image_and_blank_page(self):
        doc = example()
        doc.pdf_attachments["paper"] = colored_blank_pdf(420, 600, (1, 0.8, 0.5))
        doc.pages[0].pdf_bg = PdfBackground("paper", 0)
        doc.pages[0].images.append(ImageElement("photo.jpg", TINY_WHITE_JPG, 20, 10, 300, 220))
        doc.pages.append(NotePage(3, 500, 600))
        write_onenote(doc, self.out)
        check = verify_file(self.out)
        self.assertEqual((check["images"], check["pdf_bg_pages"], check["pages"]), (1, 1, 3))
        with zipfile.ZipFile(self.out) as z:
            root = ET.fromstring(z.read("pages/000001.xml"))
            images = root.findall(f"{{{NS}}}Image")
            self.assertEqual([i.get("backgroundImage") for i in images], ["true", "false"])
            pos = root.find(f"{{{NS}}}InkDrawing/{{{NS}}}Position")
            self.assertAlmostEqual(float(pos.get("x")), 36)
            self.assertEqual(len(root.findall(f"{{{NS}}}InkDrawing")), 1)

    @unittest.skipUnless(importlib.util.find_spec("pypdfium2") and importlib.util.find_spec("PIL"),
                         "requires inkbridge[onenote]")
    def test_single_page_continuous_layout_and_chunking(self):
        doc = example()
        doc.pdf_attachments["paper"] = colored_blank_pdf(420, 600, (1, 0.8, 0.5))
        doc.pages[0].pdf_bg = PdfBackground("paper", 0)
        doc.pages[1].pdf_bg = PdfBackground("paper", 0)
        doc.pages[0].images.append(ImageElement("photo.jpg", TINY_WHITE_JPG, 20, 10, 300, 220))
        doc.pages.append(NotePage(3, 500, 600))
        out_single = self.root / "merged.onenote.zip"
        stats = write_onenote(doc, out_single, layout="single")
        self.assertEqual(stats["onenote_pages"], 1)
        self.assertEqual(stats["pages"], 3)
        self.assertEqual(stats["pdf_bg_pages"], 2)
        self.assertEqual(stats["images"], 1)
        self.assertEqual(stats["strokes"], 3)
        check = verify_file(out_single)
        self.assertTrue(check["ok"])
        self.assertEqual(check["onenote_pages"], 1)
        with zipfile.ZipFile(out_single) as z:
            root = ET.fromstring(z.read("pages/000001.xml"))
            self.assertEqual(len(root.findall(f"{{{NS}}}Image")), 3)
            self.assertEqual(len(root.findall(f"{{{NS}}}InkDrawing")), 2)
        out_chunked = self.root / "chunked.onenote.zip"
        stats2 = write_onenote(doc, out_chunked, layout="single", max_pages_per_sheet=2)
        self.assertEqual(stats2["onenote_pages"], 2)
        self.assertEqual(stats2["pages"], 3)
        self.assertTrue(verify_file(out_chunked)["ok"])

    @unittest.skipUnless(os.name == "nt", "Windows WPF only")
    def test_windows_ink_preflight_without_opening_onenote(self):
        write_onenote(example(), self.out)
        with zipfile.ZipFile(self.out) as archive:
            archive.extractall(self.root)
        subprocess.run(["powershell.exe", "-NoProfile", "-STA", "-ExecutionPolicy", "RemoteSigned",
                        "-File", str(self.root / "Import-OneNote.ps1"), "-ValidateOnly"], check=True)
