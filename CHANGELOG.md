# Changelog

## v0.3.0 (2027-01-01)

### Highlights — 5-Format, 20-Way Full Editable Ink Loop (OneNote Bidirectional!)
- **OneNote Integrated into the Full 5-Way Loop (`hinote` ↔ `goodnotes` ↔ `notein` ↔ `starnote` ↔ `onenote`)**:
  - Removed the StarNote-only gate: all 4 tablet note formats (Huawei Notes `.hinote`, GoodNotes 6 `.goodnotes`, Notein `.in`, StarNote `.note`) can now export directly to editable OneNote ISF handwriting (`.onenote.zip` import kits on macOS/Linux/Windows, or native `.one` sections via Windows desktop OneNote).
  - Implemented `read_onenote()` supporting `.onenote.zip` kits (both `single` continuous-sheet and `split` per-page layouts) as well as standalone OneNote 2013 Page XML files, decoding Microsoft ISF strokes (coordinates, 0–1023 pressure, brush type, RGBA color, width), background images, and floating images back into InkBridge's unified IR for conversion to any of the other 4 formats.
  - Added `--onenote-layout single|split` (default `single` continuous vertical stacking with automatic page/size chunking and smart JPEG/PNG compression) and per-page `page_rects` metadata in manifest for lossless round-trip geometry.
- **CLI, GUI & Agent Skill Updated to 20-Way Matrix**:
  - `inkbridge convert`, `inkbridge batch`, `inkbridge inspect`, `inkbridge verify`, and the Tkinter desktop GUI now all accept `.onenote.zip` and OneNote XML alongside `.hinote`, `.goodnotes`, `.in`, and `.note`.
- **Tests**: Expanded test suite to **58 tests** covering all 20 conversion directions and the full **5-hop closed loop** (`hinote -> goodnotes -> notein -> starnote -> onenote -> hinote`).

## v0.2.1 (2026-12-06)

### Highlights — All 12 Directions Full True Pressure Fidelity
- **StarNote `.note` Point `f4` Cracked & Device-Verified (`reader.py`, `writer.py`)**:
  - Decoded StarNote's big-endian 32-bit `f4` point field as `>bbH` (`int8 tilt_x`, `int8 tilt_y`, `uint16 pressure 0..32767`), verified across 4,700+ real device points and controlled light-to-heavy pressure-ramp samples.
  - Fountain pen strokes (`pen_type="fountain"`) now write native StarNote `kind=5` (pressure-sensitive fountain pen) with real 15-bit pressure by default (`pressure="native"`), while ballpoint strokes write `kind=2`.
  - Switched `write_starnote()` to StarNote's native single-layer layout (`layer=0`, `currentLayerId=0`) matching real StarNote exports so imported strokes and images are immediately lasso-selectable and erasable without manually switching layers.
- **Huawei Notes Fountain Pen Pressure Fix (`hinote.py`)**:
  - Switched `"fountain"` strokes from `brush_id=2` (monoline gel/ballpoint) to device-verified **`brush_id=1`** (pressure-sensitive fountain pen) and aligned point field 2 to `0.0` matching real Huawei Notes exports.
- **GoodNotes 6 Pressure Dynamic Range (`goodnotes.py`)**:
  - Widened fountain pen pressure multiplier floor from `0.45` to `0.25` (`max(0.25, 0.20 + 0.80 * p)`) for crisp, natural thin-to-thick taper matching real iPad GoodNotes 6 strokes.

### Tests
- Expanded unit test suite to **45 tests** with strict `check_pressure=True` assertions enabled across **all 12 directions, all 12 round-trips, and the full 4-hop chain (`hinote -> goodnotes -> notein -> starnote -> hinote`)**.

---

## v0.2.0 (2026-12-06)

### Highlights — 4-Format, 12-Way Bidirectional Conversion
- **StarNote (`.note`) Full Bidirectional Support**: Merged `@Doureamon`'s PR #2 (`feat(formats): add StarNote (.note) write-only adapter`) and completed `read_starnote()` (`src/inkbridge/formats/starnote/reader.py`), expanding InkBridge from 6-way to **12-way full bidirectional conversion** across **Huawei Notes (`.hinote`) ↔ GoodNotes 6 (`.goodnotes`) ↔ Notein (`.in`) ↔ StarNote (`.note`)**.
- **Native StarNote Reader (`reader.py`)**:
  - Decodes `note/pb/note_info`, `virtual/page/pb/*`, big-endian external point containers (`point/<page>/<page>#<group>#points`), and repeated `field 1` shape ZIPs (`<doc>/shape/*.zip`).
  - Applies 3×3 affine transform matrices (`field 8`) for moved/scaled/rotated strokes and floating images (`type 19`), and resolves native `import_pdf` page backgrounds via `pageReferenceId` (`pdf-<xref>-<gen>`) and `pageIndex`.
  - Automatically skips deleted pages (`field 5 != 0` / `note_info field 44`), deleted shapes (`field 15 != 0`), undo history archives under `stash/`, and empty built-in StarNote cover pages (`cover_*.svg`).
  - Reads page background colors from `template/json/<page_id>.template_json`.

### Bug Fixes & Packaging
- **Notein Blank Paper Rendering (`notein.py`)**: Wrap blank solid-color pages and default template pages in Notein's native `LambdaPaperTheme` (`baseTheme: ColorPaperTheme` + transparent `NewLinePaperStyle`) so solid-color pages render crisp white/colored paper instead of a grey fallback card on Notein devices.
- **StarNote Verifier (`writer.py`)**: Restrict shape scanning to active `<doc>/shape/*.zip` (ignoring `stash/`), normalize omitted default `layer` fields, and allow zero-stroke PDF-only pages to pass verification cleanly.
- **CLI, GUI & Standalone Binaries**: Added `*.note` support to `inkbridge batch` and the Tkinter GUI file/folder pickers, declared `shell.note` in `setup.py`, and added `--collect-data inkbridge` to `scripts/build_binary.py` so PyInstaller `.exe` / `.app` builds bundle `shell.note`.
- **AI Agent Skills & Docs**: Updated `README.md`, `SKILL.md`, `skills/inkbridge/SKILL.md`, `.agents/skills/inkbridge/SKILL.md`, and `AGENTS.md` to the 12-way matrix with honest StarNote fidelity disclosures (uniform nominal pressure across `.note`, fixed image/ink layer ordering).

### Tests
- Expanded unit test suite to **44 tests** covering all 12 conversion directions, 12 round-trips, 4-hop full chain (`hinote -> goodnotes -> notein -> starnote -> hinote`), StarNote deleted records / `stash/` / empty cover filtering, rotated images, PDF backgrounds, Notein `LambdaPaperTheme`, and CLI `--json`.

---

## v0.1.1 (2026-12-06)

### Bug Fixes
- **GoodNotes 6 Reader (`goodnotes.py`)**: Skip deleted objects marked with `field 3 = 1` in the `notes/<page>` record header so deleted images and strokes stored in GoodNotes event snapshots are no longer resurrected during conversion. Thanks to `@Doureamon` for reporting and verifying this in Issue #1!
- **GoodNotes 6 Verifier (`goodnotes.py`)**:
  - Skip deleted `field 3 = 1` objects when counting live strokes/images (and report `deleted_objects` separately).
  - Resolve attachments by both logical UUID (`index.attachments.pb` field 1) and blob filename (`attachments/<uuid>`) so real iPad exports with distinct logical/blob UUIDs pass `inkbridge verify` cleanly.

### Tests
- Added `test_goodnotes_deleted_records_not_resurrected` covering deleted image & stroke filtering across `read_document`, `verify_file`, and downstream `.in` / `.hinote` conversions.

---

## v0.1.0 (2026-12-03)
- Initial release: lossless 6-way editable handwriting notebook converter (`Huawei Notes .hinote` ↔ `GoodNotes 6 .goodnotes` ↔ `Notein .in`), CLI, Tkinter desktop GUI, cross-platform binaries, and universal AI Agent Skill.
