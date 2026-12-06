# Changelog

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
