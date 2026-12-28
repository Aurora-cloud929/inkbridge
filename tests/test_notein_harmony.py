"""Exercise the HarmonyOS archive with synthetic notebook content."""

import json
import sqlite3
import tempfile
import unittest
import zipfile
from contextlib import closing
from pathlib import Path

from inkbridge.formats.notein_harmony import write_harmony_notein
from inkbridge.ir import NoteDocument, NotePage, Stroke, StrokePoint


class HarmonyNoteinTests(unittest.TestCase):
    def test_export_splits_reversals_and_writes_highlights(self):
        points = [StrokePoint(10, 10), StrokePoint(20, 20), StrokePoint(30, 10)]
        pen = Stroke(points, 2, (0, 0, 0, 1))
        highlight = Stroke(points[:2], 5, (1, 1, 0, 0.5), "highlighter")
        document = NoteDocument("Synthetic notebook", [
            NotePage(1, 1240, 1754, strokes=[pen, highlight]),
            NotePage(2, 1754, 1240),
        ])
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.notein"
            result = write_harmony_notein(document, path, page_ink={1: (4, 1.5)})
            self.assertEqual((result["pages"], result["strokes"], result["shapes"]), (2, 2, 1))
            with zipfile.ZipFile(path) as archive:
                self.assertIsNone(archive.testzip())
                meta = json.loads(archive.read("note_meta.json"))
                name = f"note_database_note_{meta['id']}_db"
                self.assertEqual(meta["userId"], "")
                database = Path(archive.extract(name, directory))
            with closing(sqlite3.connect(database)) as db:
                self.assertEqual(db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
                self.assertEqual(db.execute("PRAGMA user_version").fetchone(), (27,))
                first, second = [json.loads(row[0]) for row in db.execute(
                    "SELECT record_json FROM StrokeEntity ORDER BY creation_time")]
                self.assertEqual(first["ink"]["recipeId"], "harmony-ballpoint-solid-v1")
                self.assertEqual(first["ink"]["seed"], 0)
                self.assertEqual(first["width"], 1.5)
                self.assertEqual(first["ink"]["inputs"][-1]["x"], second["ink"]["inputs"][0]["x"])
                self.assertEqual(db.execute("SELECT ink_version FROM InkPageVersion").fetchall(), [(2,)])
                self.assertEqual(db.execute("SELECT type FROM ShapeEntity").fetchone(), (7,))
            with self.assertRaises(FileExistsError):
                write_harmony_notein(document, path)
