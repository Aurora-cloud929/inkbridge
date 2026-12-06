# Changelog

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
