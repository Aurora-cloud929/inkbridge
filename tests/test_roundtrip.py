"""
Comprehensive synthetic 12-way conversion and round-trip tests for InkBridge
across all 4 formats: Huawei Notes (.hinote), GoodNotes 6 (.goodnotes),
Notein (.in), and StarNote (.note).
Does not rely on any private user files.
"""

from __future__ import annotations

import json
import math
import math
import os
import subprocess
import sys
import tempfile
import unittest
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
from inkbridge.formats import FORMAT_EXTENSIONS, read_document, write_document
from inkbridge.pdf_utils import TINY_WHITE_JPG, colored_blank_pdf, pdf_page_count


def _build_synthetic_pdf() -> bytes:
    """Create a 2-page synthetic vector PDF with text (page 1 portrait, page 2 landscape)."""
    from io import BytesIO
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

    def _make_vector_page(w: float, h: float, rgb: tuple, label: str):
        base = PdfReader(BytesIO(colored_blank_pdf(w, h, rgb))).pages[0]
        font = DictionaryObject(
            {
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            }
        )
        res = base.get("/Resources")
        if res is None:
            res = DictionaryObject()
            base[NameObject("/Resources")] = res
        res[NameObject("/Font")] = DictionaryObject({NameObject("/F1"): font})
        stream = DecodedStreamObject()
        stream.set_data(
            f"q {rgb[0]:.3f} {rgb[1]:.3f} {rgb[2]:.3f} rg 0 0 {w:.2f} {h:.2f} re f Q\n"
            f"BT /F1 18 Tf 0 0 0 rg 40 {h - 60:.2f} Td ({label}) Tj ET\n".encode("ascii")
        )
        base[NameObject("/Contents")] = stream
        return base

    w = PdfWriter()
    w.add_page(_make_vector_page(595.0, 842.0, (0.98, 0.96, 0.90), "InkBridge Synthetic Page 1"))
    w.add_page(_make_vector_page(842.0, 595.0, (0.90, 0.95, 0.98), "InkBridge Synthetic Page 2"))
    buf = BytesIO()
    w.write(buf)
    return buf.getvalue()


def _build_rich_document() -> NoteDocument:
    """
    Build a 3-page rich canonical NoteDocument containing:
      - Page 1 (portrait): pure red & pure blue pressure-ramped strokes + rotated floating image
      - Page 2 (portrait): PDF background page 0 + highlighter stroke
      - Page 3 (landscape): PDF background page 1 + green pressure stroke + floating image
    """
    pdf_bytes = _build_synthetic_pdf()
    pdf_id = "synth-pdf-001"

    red_stroke = Stroke(
        pen_type="fountain",
        rgba=(1.0, 0.0, 0.0, 1.0),  # pure red
        width=6.0,
        points=[
            StrokePoint(100.0, 120.0, 0.25),
            StrokePoint(200.0, 160.0, 0.60),
            StrokePoint(320.0, 210.0, 0.95),
            StrokePoint(420.0, 240.0, 0.35),
        ],
    )
    blue_stroke = Stroke(
        pen_type="ballpoint",
        rgba=(0.0, 0.0, 1.0, 1.0),  # pure blue
        width=5.0,
        points=[
            StrokePoint(150.0, 350.0, 0.5),
            StrokePoint(300.0, 400.0, 0.5),
            StrokePoint(450.0, 450.0, 0.5),
        ],
    )
    green_stroke = Stroke(
        pen_type="fountain",
        rgba=(0.0, 0.8, 0.1, 1.0),
        width=7.0,
        points=[
            StrokePoint(120.0, 100.0, 0.3),
            StrokePoint(400.0, 260.0, 0.85),
            StrokePoint(680.0, 380.0, 0.4),
        ],
    )
    hl_stroke = Stroke(
        pen_type="highlighter",
        rgba=(1.0, 0.9, 0.0, 0.4),
        width=18.0,
        points=[
            StrokePoint(120.0, 200.0, 0.5),
            StrokePoint(480.0, 200.0, 0.5),
        ],
    )

    img1 = ImageElement(
        filename="img1.jpg",
        data=TINY_WHITE_JPG,
        x=250.0,
        y=500.0,
        w=220.0,
        h=160.0,
        angle_rad=math.radians(15.0),
    )
    img2 = ImageElement(
        filename="img2.jpg",
        data=TINY_WHITE_JPG,
        x=520.0,
        y=180.0,
        w=180.0,
        h=140.0,
        angle_rad=0.0,
    )

    p1 = NotePage(
        page_number=1,
        width=1000.0,
        height=1414.0,
        bg_rgb=(1.0, 1.0, 1.0),
        strokes=[red_stroke, blue_stroke],
        images=[img1],
    )
    p2 = NotePage(
        page_number=2,
        width=1000.0,
        height=1414.0,
        bg_rgb=(1.0, 1.0, 1.0),
        strokes=[hl_stroke],
        pdf_bg=PdfBackground(pdf_id=pdf_id, page_index=0),
    )
    p3 = NotePage(
        page_number=3,
        width=1414.0,
        height=1000.0,
        bg_rgb=(1.0, 1.0, 1.0),
        strokes=[green_stroke],
        images=[img2],
        pdf_bg=PdfBackground(pdf_id=pdf_id, page_index=1),
    )

    return NoteDocument(
        title="InkBridge Synthetic Test",
        pages=[p1, p2, p3],
        pdf_attachments={pdf_id: pdf_bytes},
        source_format="synthetic",
    )


class TestSixWayConversion(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.doc = _build_rich_document()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _assert_doc_fidelity(
        self,
        doc: NoteDocument,
        label: str,
        check_pdf_pages: bool = True,
        check_pressure: bool = True,
    ) -> None:
        self.assertEqual(len(doc.pages), 3, f"{label}: expected 3 pages")
        # Page 1: portrait, 2 strokes (red & blue), 1 floating image
        p1 = doc.pages[0]
        self.assertLess(p1.width, p1.height, f"{label}: page 1 should remain portrait")
        self.assertEqual(len(p1.strokes), 2, f"{label}: page 1 stroke count")
        self.assertEqual(len(p1.images), 1, f"{label}: page 1 floating image count")

        # Verify red and blue did not swap (BGR vs RGB check)
        colors = [s.rgba for s in p1.strokes]
        has_red = any(r > 0.75 and b < 0.25 for r, g, b, a in colors)
        has_blue = any(b > 0.75 and r < 0.25 for r, g, b, a in colors)
        self.assertTrue(has_red, f"{label}: pure red stroke lost or channel-swapped: {colors}")
        self.assertTrue(has_blue, f"{label}: pure blue stroke lost or channel-swapped: {colors}")

        # Verify pressure variation survived on red stroke (for pressure-preserving formats)
        if check_pressure:
            red_strokes = [s for s in p1.strokes if s.rgba[0] > 0.75 and s.rgba[2] < 0.25]
            pressures = [pt.pressure for pt in red_strokes[0].points]
            self.assertGreater(
                max(pressures) - min(pressures),
                0.15,
                f"{label}: pressure variation collapsed: {pressures}",
            )

        # Page 2: portrait with PDF background + 1 highlighter stroke
        p2 = doc.pages[1]
        self.assertEqual(len(p2.strokes), 1, f"{label}: page 2 stroke count")
        if check_pdf_pages:
            self.assertIsNotNone(p2.pdf_bg, f"{label}: page 2 missing PDF background")

        # Page 3: landscape, 1 green stroke, 1 image, PDF background
        p3 = doc.pages[2]
        self.assertGreater(p3.width, p3.height, f"{label}: page 3 should remain landscape ({p3.width}x{p3.height})")
        self.assertEqual(len(p3.strokes), 1, f"{label}: page 3 stroke count")
        if check_pdf_pages:
            self.assertEqual(len(p3.images), 1, f"{label}: page 3 image count")
            self.assertIsNotNone(p3.pdf_bg, f"{label}: page 3 missing PDF background")
            self.assertGreaterEqual(len(doc.pdf_attachments), 1, f"{label}: missing PDF attachment bytes")
            for pdf_bytes in doc.pdf_attachments.values():
                self.assertGreaterEqual(pdf_page_count(pdf_bytes), 1)
        else:
            # After rasterizing PDF backgrounds (e.g., through OneNote), the background
            # is preserved either as bg_image or as a bottom-layer image element alongside img2.
            self.assertEqual(
                len(p3.images) + int(p3.bg_image is not None),
                2,
                f"{label}: page 3 expected rasterized bg + floating image (images={len(p3.images)}, bg_image={p3.bg_image is not None})",
            )

    def test_all_four_native_write_read_verify(self) -> None:
        for fmt in ("hinote", "goodnotes", "notein", "starnote"):
            out = self.tmp / f"base{FORMAT_EXTENSIONS[fmt]}"
            write_document(self.doc, out, target_format=fmt)
            ver = verify_file(out, fmt=fmt)
            self.assertTrue(ver.get("ok"), f"{fmt} verify failed: {ver}")
            back = read_document(out, fmt=fmt)
            self._assert_doc_fidelity(back, f"native-{fmt}", check_pressure=True)

    def test_all_twelve_directions_and_roundtrips(self) -> None:
        formats = ("hinote", "goodnotes", "notein", "starnote")
        seeds = {}
        for fmt in formats:
            p = self.tmp / f"seed_{fmt}{FORMAT_EXTENSIONS[fmt]}"
            write_document(self.doc, p, target_format=fmt)
            seeds[fmt] = p

        for src in formats:
            for dst in formats:
                if src == dst:
                    continue
                step1 = self.tmp / f"{src}_to_{dst}{FORMAT_EXTENSIONS[dst]}"
                res1 = convert(seeds[src], dst, step1, verify=True)
                self.assertTrue(res1["ok"])
                self.assertTrue(res1["verify"]["ok"])
                doc1 = read_document(step1, fmt=dst)
                self._assert_doc_fidelity(doc1, f"{src}->{dst}", check_pressure=True)

                # Round-trip back to src
                step2 = self.tmp / f"{src}_to_{dst}_to_{src}{FORMAT_EXTENSIONS[src]}"
                res2 = convert(step1, src, step2, verify=True)
                self.assertTrue(res2["ok"])
                self.assertTrue(res2["verify"]["ok"])
                doc2 = read_document(step2, fmt=src)
                self._assert_doc_fidelity(doc2, f"{src}->{dst}->{src}", check_pressure=True)

    def test_four_format_full_chain_loop(self) -> None:
        """Full 4-hop chain: hinote -> goodnotes -> notein -> starnote -> hinote (with pressure)."""
        p_hw = self.tmp / "chain_0.hinote"
        write_document(self.doc, p_hw, target_format="hinote")

        p_gn = self.tmp / "chain_1.goodnotes"
        p_in = self.tmp / "chain_2.in"
        p_sn = self.tmp / "chain_3.note"
        p_hw2 = self.tmp / "chain_4.hinote"

        for src_p, dst_fmt, dst_p in (
            (p_hw, "goodnotes", p_gn),
            (p_gn, "notein", p_in),
            (p_in, "starnote", p_sn),
            (p_sn, "hinote", p_hw2),
        ):
            res = convert(src_p, dst_fmt, dst_p, verify=True)
            self.assertTrue(res["ok"], f"chain step -> {dst_fmt} failed: {res}")
            self.assertTrue(res["verify"]["ok"], f"chain verify -> {dst_fmt} failed: {res}")

        final_doc = read_document(p_hw2, fmt="hinote")
        self._assert_doc_fidelity(final_doc, "4-hop-chain", check_pressure=True)

    def test_five_format_20way_and_full_closed_loop(self) -> None:
        """Full 5-format 20-way matrix and 5-hop closed loop including OneNote (.onenote.zip)."""
        import importlib.util
        if not (importlib.util.find_spec("pypdfium2") and importlib.util.find_spec("PIL")):
            self.skipTest("requires inkbridge[onenote] (pypdfium2 + PIL)")

        formats = ("hinote", "goodnotes", "notein", "starnote", "onenote")
        seeds = {}
        for fmt in formats:
            p = self.tmp / f"seed5_{fmt}{FORMAT_EXTENSIONS[fmt]}"
            write_document(self.doc, p, target_format=fmt)
            seeds[fmt] = p

        # Test all 8 new OneNote directions (4 into OneNote + 4 out of OneNote)
        for other in ("hinote", "goodnotes", "notein", "starnote"):
            to_one = self.tmp / f"m_{other}_to_one.onenote.zip"
            r1 = convert(seeds[other], "onenote", to_one, verify=True, onenote_options={"layout": "single"})
            self.assertTrue(r1["ok"] and r1["verify"]["ok"], f"{other}->onenote failed: {r1}")
            doc_one = read_document(to_one, fmt="onenote")
            self._assert_doc_fidelity(doc_one, f"{other}->onenote", check_pdf_pages=False, check_pressure=True)

            from_one = self.tmp / f"m_one_to_{other}{FORMAT_EXTENSIONS[other]}"
            r2 = convert(seeds["onenote"], other, from_one, verify=True)
            self.assertTrue(r2["ok"] and r2["verify"]["ok"], f"onenote->{other} failed: {r2}")
            doc_back = read_document(from_one, fmt=other)
            self._assert_doc_fidelity(doc_back, f"onenote->{other}", check_pdf_pages=False, check_pressure=True)

        # Full 5-hop closed loop: hinote -> goodnotes -> notein -> starnote -> onenote -> hinote
        chain = [
            (seeds["hinote"], "goodnotes", self.tmp / "loop5_1.goodnotes"),
            (self.tmp / "loop5_1.goodnotes", "notein", self.tmp / "loop5_2.in"),
            (self.tmp / "loop5_2.in", "starnote", self.tmp / "loop5_3.note"),
            (self.tmp / "loop5_3.note", "onenote", self.tmp / "loop5_4.onenote.zip"),
            (self.tmp / "loop5_4.onenote.zip", "hinote", self.tmp / "loop5_5.hinote"),
        ]
        for src_p, dst_fmt, dst_p in chain:
            res = convert(src_p, dst_fmt, dst_p, verify=True)
            self.assertTrue(res["ok"] and res["verify"]["ok"], f"5-hop step -> {dst_fmt} failed: {res}")
        final5 = read_document(self.tmp / "loop5_5.hinote", fmt="hinote")
        self._assert_doc_fidelity(final5, "5-hop-closed-loop", check_pdf_pages=False, check_pressure=True)

    def test_cli_json_commands(self) -> None:
        seed = self.tmp / "cli_seed.hinote"
        write_document(self.doc, seed, target_format="hinote")
        out_gn = self.tmp / "cli_out.goodnotes"
        batch_dir = self.tmp / "batch_out"

        def run_cli(*args: str) -> dict:
            env = os.environ.copy()
            src_dir = str(Path(__file__).resolve().parents[1] / "src")
            env["PYTHONPATH"] = f"{src_dir}{os.pathsep}{env['PYTHONPATH']}" if env.get("PYTHONPATH") else src_dir
            proc = subprocess.run(
                [sys.executable, "-m", "inkbridge", *args],
                capture_output=True,
                text=True,
                env=env,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, f"CLI failed ({args}): {proc.stdout}\n{proc.stderr}")
            return json.loads(proc.stdout)

        insp = run_cli("inspect", str(seed), "--json")
        self.assertTrue(insp["ok"])
        self.assertEqual(insp["pages"], 3)
        self.assertEqual(insp["strokes"], 4)
        self.assertEqual(insp["images"], 2)

        conv = run_cli("convert", str(seed), "--to", "goodnotes", "-o", str(out_gn), "--json")
        self.assertTrue(conv["ok"])
        self.assertTrue(conv["verify"]["ok"])
        self.assertEqual(conv["stats"]["pages"], 3)

        ver = run_cli("verify", str(out_gn), "--json")
        self.assertTrue(ver["ok"])

        out_sn = self.tmp / "cli_out.note"
        conv_sn = run_cli("convert", str(out_gn), "--to", "starnote", "-o", str(out_sn), "--json")
        self.assertTrue(conv_sn["ok"])
        self.assertTrue(conv_sn["verify"]["ok"])
        insp_sn = run_cli("inspect", str(out_sn), "--json")
        self.assertTrue(insp_sn["ok"])
        self.assertEqual(insp_sn["format"], "starnote")
        self.assertEqual(insp_sn["pages"], 3)
        self.assertEqual(insp_sn["strokes"], 4)
        self.assertEqual(insp_sn["images"], 2)

        batch = run_cli("batch", str(self.tmp), "--to", "notein", "-o", str(batch_dir), "--json")
        self.assertTrue(batch["ok"])
        self.assertGreaterEqual(batch["succeeded"], 3)

    def test_goodnotes_degenerate_and_ballpoint_strokes(self) -> None:
        """Regression test: 6 identical points & ballpoint strokes must produce valid Schema-24 TPL."""
        dup_stroke = Stroke(
            pen_type="fountain",
            rgba=(0.8, 0.1, 0.1, 1.0),
            width=5.0,
            points=[StrokePoint(100.0, 200.0, 0.6)] * 6,
        )
        bp_stroke = Stroke(
            pen_type="ballpoint",
            rgba=(0.0, 0.0, 0.0, 1.0),
            width=3.5,
            points=[
                StrokePoint(50.0, 50.0, 0.5),
                StrokePoint(50.0, 50.0, 0.5),
                StrokePoint(120.0, 90.0, 0.5),
                StrokePoint(200.0, 140.0, 0.5),
            ],
        )
        doc = NoteDocument(
            title="Degenerate Regression",
            pages=[NotePage(page_number=1, width=1000.0, height=1414.0, strokes=[dup_stroke, bp_stroke])],
        )
        out_vec = self.tmp / "reg_vec.goodnotes"
        write_document(doc, out_vec, target_format="goodnotes", stroke_mode="vector")
        self.assertTrue(verify_file(out_vec, fmt="goodnotes")["ok"])

        out_bp = self.tmp / "reg_bp.goodnotes"
        write_document(doc, out_bp, target_format="goodnotes", stroke_mode="ballpoint")
        self.assertTrue(verify_file(out_bp, fmt="goodnotes")["ok"])

    def test_goodnotes_image_below_stroke_zindex(self) -> None:
        """Regression test: floating images must have strictly lower z-index rank than strokes."""
        import zipfile
        from inkbridge.formats.goodnotes import iter_length_delimited, parse_pb_fields

        out_gn = self.tmp / "zorder.goodnotes"
        write_document(self.doc, out_gn, target_format="goodnotes")
        self.assertTrue(verify_file(out_gn, fmt="goodnotes")["ok"])

        with zipfile.ZipFile(out_gn, "r") as z:
            note_blobs = [n for n in z.namelist() if n.startswith("notes/")]
            checked = False
            for nf in note_blobs:
                recs = list(iter_length_delimited(z.read(nf)))
                img_ranks, str_ranks = [], []
                for i in range(0, len(recs), 2):
                    c = {f: v for f, _, v in parse_pb_fields(recs[i + 1])}
                    if 1 in c:
                        ic = {f: v for f, _, v in parse_pb_fields(c[1])}
                        entry = dict((sf, sv) for sf, _, sv in parse_pb_fields(parse_pb_fields(ic[5])[0][2]))
                        img_ranks.append(entry.get(1, 0))
                    elif 7 in c:
                        sc = {f: v for f, _, v in parse_pb_fields(c[7])}
                        entry = dict((sf, sv) for sf, _, sv in parse_pb_fields(parse_pb_fields(sc[7])[0][2]))
                        str_ranks.append(entry.get(1, 0))
                if img_ranks and str_ranks:
                    checked = True
                    self.assertLess(max(img_ranks), min(str_ranks))
            self.assertTrue(checked, "Expected at least one page with both images and strokes")

    def test_goodnotes_deleted_records_not_resurrected(self) -> None:
        """Regression test (Issue #1): deleted GoodNotes records (header field 3 = 1) must not be resurrected."""
        import zipfile
        from inkbridge.formats.goodnotes import iter_length_delimited, pb_record, pb_varint_field

        # Build a 1-page GoodNotes file with 2 images and 2 strokes, then mark 1 image + 1 stroke deleted (f3=1)
        doc = NoteDocument(
            title="Deleted Record Regression",
            pages=[
                NotePage(
                    page_number=1,
                    width=1000.0,
                    height=1414.0,
                    strokes=[
                        Stroke(
                            pen_type="fountain",
                            rgba=(1.0, 0.0, 0.0, 1.0),
                            width=5.0,
                            points=[StrokePoint(100.0, 100.0, 0.6), StrokePoint(300.0, 150.0, 0.8)],
                        ),
                        Stroke(
                            pen_type="fountain",
                            rgba=(0.0, 0.0, 1.0, 1.0),
                            width=5.0,
                            points=[StrokePoint(100.0, 300.0, 0.6), StrokePoint(300.0, 350.0, 0.8)],
                        ),
                    ],
                    images=[
                        ImageElement(filename="keep.jpg", data=TINY_WHITE_JPG, x=100.0, y=500.0, w=200.0, h=150.0),
                        ImageElement(filename="deleted.jpg", data=TINY_WHITE_JPG, x=400.0, y=500.0, w=200.0, h=150.0),
                    ],
                )
            ],
        )
        raw_gn = self.tmp / "with_deleted_src.goodnotes"
        mutated_gn = self.tmp / "with_deleted_mutated.goodnotes"
        write_document(doc, raw_gn, target_format="goodnotes")

        # Mark the 2nd image (pair index 1) and 2nd stroke (pair index 3) deleted via header field 3 = 1
        with zipfile.ZipFile(raw_gn, "r") as zin, zipfile.ZipFile(mutated_gn, "w", zipfile.ZIP_DEFLATED) as zout:
            for item in zin.infolist():
                data = zin.read(item.filename)
                if item.filename.startswith("notes/"):
                    recs = list(iter_length_delimited(data))
                    self.assertEqual(len(recs), 8)  # 4 objects * 2 records
                    out_stream = bytearray()
                    for pair_idx in range(4):
                        hdr = recs[pair_idx * 2]
                        cnt = recs[pair_idx * 2 + 1]
                        if pair_idx in (1, 3):
                            hdr = hdr + pb_varint_field(3, 1)
                        out_stream.extend(pb_record(hdr))
                        out_stream.extend(pb_record(cnt))
                    data = bytes(out_stream)
                zout.writestr(item, data)

        # Verify reader, verifier, and downstream conversions drop the deleted image & stroke
        ver = verify_file(mutated_gn, fmt="goodnotes")
        self.assertTrue(ver["ok"])
        self.assertEqual(ver["images"], 1)
        self.assertEqual(ver["strokes"], 1)
        self.assertEqual(ver["deleted_objects"], 2)

        parsed = read_document(mutated_gn, fmt="goodnotes")
        self.assertEqual(len(parsed.pages[0].images), 1)
        self.assertEqual(len(parsed.pages[0].strokes), 1)

        out_in = self.tmp / "from_deleted.in"
        res_in = convert(mutated_gn, "notein", out_in, verify=True)
        self.assertEqual(res_in["stats"]["images"], 1)
        self.assertEqual(res_in["stats"]["strokes"], 1)

        out_hw = self.tmp / "from_deleted.hinote"
        res_hw = convert(mutated_gn, "hinote", out_hw, verify=True)
        self.assertEqual(res_hw["stats"]["images"], 1)
        self.assertEqual(res_hw["stats"]["strokes"], 1)

    def test_notein_blank_page_uses_lambda_paper_theme(self) -> None:
        """Regression test: Notein blank pages must wrap ColorPaperTheme in LambdaPaperTheme."""
        import sqlite3
        import zipfile

        out_in = self.tmp / "lambda_theme.in"
        write_document(self.doc, out_in, target_format="notein")
        self.assertTrue(verify_file(out_in, fmt="notein")["ok"])

        with zipfile.ZipFile(out_in, "r") as z:
            db_name = next(n for n in z.namelist() if n.endswith("_db"))
            db_path = self.tmp / "check.db"
            db_path.write_bytes(z.read(db_name))

        con = sqlite3.connect(str(db_path))
        themes = [json.loads(r[0]) for r in con.execute("SELECT paper_theme FROM PageEntity")]
        con.close()
        non_pdf = [t for t in themes if not t["type"].endswith("PdfPaperTheme")]
        self.assertTrue(non_pdf)
        for t in non_pdf:
            self.assertTrue(t["type"].endswith("LambdaPaperTheme"), t)
            self.assertEqual(t["baseTheme"]["type"], "com.orion.notein.domain.models.papertheme.ColorPaperTheme")
            self.assertEqual(t["paperStyle"]["foregroundAlpha"], 0.0)


if __name__ == "__main__":
    unittest.main()
