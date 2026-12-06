# AGENTS.md — InkBridge

This repository contains **InkBridge**, a 12-way editable handwriting notebook converter between **Huawei Notes (`.hinote`)**, **GoodNotes 6 (`.goodnotes`, Schema 24)**, **Notein 一笔记 (`.in`, Room SQLite v33)**, and **StarNote (`.note`, Onyx Boox `com.onyx.galaxy.note`)**.

## AI Agent Skill Entry Point
- Canonical skill instructions: `skills/inkbridge/SKILL.md` (mirrored in `.agents/skills/inkbridge/SKILL.md` and `SKILL.md`).
- Prefer calling `inkbridge <subcommand> --json` (or `PYTHONPATH=src python3 -m inkbridge <subcommand> --json`) for machine-readable output.

## Architecture
- `src/inkbridge/ir.py`: Canonical intermediate representation (`NoteDocument`, `NotePage`, `Stroke`, `StrokePoint`, `ImageElement`, `PdfBackground`).
- `src/inkbridge/pdf_utils.py`: Pure-Python + `pypdf` lossless vector PDF imposition & blank/image page synthesis.
- `src/inkbridge/formats/hinote.py`: Huawei Notes `.hinote` (`PENCILENGINE` big-endian binary strokes + GZIP `.jhinote` + attachments).
- `src/inkbridge/formats/goodnotes.py`: GoodNotes 6 Schema 24 (protobuf events + `bv4`/`TPL` vector strokes + native `image_content` + PDF templates).
- `src/inkbridge/formats/notein.py` & `notein_schema.py`: Notein `.in` (Room SQLite v33 DDL + `StrokeEntity` + `ImageEntity` + `PdfPaperTheme` / `LocalUriPaperTheme`).
- `src/inkbridge/formats/starnote/`: StarNote `.note` bidirectional adapter (`reader.py`, `writer.py`, `proto.py`, `assets.py`, `shell.py`, bundled 5.4 KB `shell.note`).
- `src/inkbridge/cli.py`: CLI (`convert`, `batch`, `inspect`, `verify`, `gui`).
- `src/inkbridge/gui.py`: Zero-external-dependency Tkinter desktop GUI.

## Critical Format Invariants (Do Not Break)
1. **GoodNotes 6 (`goodnotes.py`):**
   - `clock.f2` (actor ID) must be `uint32` (`1 <= actor <= 0xFFFFFFFF`).
   - Native image wrappers (`kind=1`) must include `f4 = att_uuid`; strokes must omit `f4`.
   - Image `attachment_event.f12` must be `b""`; PDF `attachment_event.f12` must be `{1: 1, 2: page_count}`.
   - Logical attachment UUID (`attachment_event.f1`) may differ from ZIP file name (`attachment_event.f2`) on real iPad exports — always map `f1 -> f2`.
   - Event record headers with `field 3 == 1` mark deleted objects — always skip them so deleted images/strokes are never resurrected.
2. **Huawei Notes (`hinote.py`):**
   - `PENCILENGINE` brush color float order is **`(B, G, R, A)`**, not `(R, G, B, A)`.
   - `brush_id`: `1` = pressure fountain pen, `0` = ballpoint, `2` = gel/highlighter; point field 2 = `0.0`.
   - Point actions follow `[4 (DOWN), 6 (MOVE)..., 5 (UP)]`.
3. **Notein (`notein.py`):**
   - `PageEntity.paper_spec` always stores `(short_edge, long_edge)`; when `page_orientation == "HORIZONTAL"`, actual canvas dimensions swap to `(long_edge, short_edge)`.
   - `StrokeEntity` pen type: `0` = pressure fountain pen, `1` = ballpoint, `2` = highlighter; blank solid-color pages must wrap `ColorPaperTheme` inside `LambdaPaperTheme`.
   - SQLite `PRAGMA user_version = 33`, `room_master_table` identity hash `c79bc6702ef7b3f595246fdff43adcf4`, and exact 32 Room DDL statements must match `notein_schema.py`.
4. **StarNote (`starnote/`):**
   - Outer shape ZIP payloads and `virtual/page/pb/*` use repeated `field 1`; never collapse to last occurrence.
   - Skip deleted pages (`field 5 != 0` or listed in `note_info field 44`), deleted shapes (`field 15 != 0`), undo history under `stash/`, and empty cover templates (`cover_*.svg`).
   - Point container integers and floats are big-endian, with trailing `u32 duration` after the points (`length = 16*N + 4`); point `f4` packs `>bbH(int8 tilt_x, int8 tilt_y, uint16 pressure 0..32767)`; stroke/group/container UUIDs must stay distinct.
   - Shape pen types: `5` = pressure fountain pen, `2` = ballpoint, `19` = image; keep active objects on single native layer `0` (`f6` omitted, `currentLayerId=0`) so StarNote allows immediate lasso/eraser editing.
   - Keep `shell.note` declared in `pyproject.toml`, `setup.py`, and PyInstaller `--collect-data inkbridge`.

## Testing
```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```
Never commit private user notebook files (`.hinote`, `.goodnotes`, `.in`, `.note`) to this repository.
