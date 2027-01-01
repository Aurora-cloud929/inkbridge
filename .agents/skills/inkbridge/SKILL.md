---
name: inkbridge
description: >
  Convert editable handwriting across 5 formats in all 20 directions: Huawei
  Notes (.hinote), GoodNotes 6 (.goodnotes), Notein (.in), StarNote (.note),
  and OneNote (.onenote.zip ISF ink kit / OneNote XML / Windows .one). Inspect,
  verify, and batch convert notes. 用于五大主流手写笔记 20 向可编辑墨迹互转（含 OneNote 双向互转）、选页与批量转换。
---

# InkBridge — Universal 5-Format 20-Way Handwriting Converter Skill

Use `inkbridge` to inspect, convert, batch-convert, and verify editable handwriting notebooks across all **5 formats (20 directions)**:
- **Huawei Notes** (`.hinote`)
- **GoodNotes 6** (`.goodnotes`)
- **Notein 一笔记** (`.in`)
- **StarNote** (`.note`)
- **OneNote** (`.onenote.zip` ISF import/export kit, OneNote Page XML, or native `.one` section on Windows desktop OneNote)

## Supported 20-Way Fidelity Matrix

| Source ↔ Target | Pressure Vector Strokes | Native Editable Images | Page Backgrounds |
| --- | :---: | :---: | :---: |
| `.hinote` ↔ `.goodnotes` ↔ `.in` ↔ `.note` | Yes (native pressure) | Yes | Lossless Vector PDF |
| Any of the above ↔ OneNote (`.onenote.zip` / `.one`) | Yes (Microsoft ISF 0–1023 pressure) | Yes | High-res aligned background |

## Prerequisites

```bash
command -v inkbridge || python3 -m inkbridge --version
# Optional PDF/image extras for OneNote export:
python3 -m pip install -e '.[onenote]'
```

## Standard Commands (Always Prefer `--json` for Agents)

```bash
# Inspect any supported notebook
inkbridge inspect "/path/to/note.hinote" --json
inkbridge inspect "/path/to/note.onenote.zip" --json

# Convert between any of the 5 formats (--to hinote|goodnotes|notein|starnote|onenote)
inkbridge convert "/path/to/note.hinote" --to onenote -o "/path/to/note.onenote.zip" --json
inkbridge convert "/path/to/note.onenote.zip" --to goodnotes -o "/path/to/note.goodnotes" --json
inkbridge convert "/path/to/note.goodnotes" --to notein -o "/path/to/note.in" --json
inkbridge convert "/path/to/note.in" --to starnote -o "/path/to/note.note" --json

# OneNote layout options: single (default, continuous page) or split (1 page per source page)
inkbridge convert "/path/to/course.note" --to onenote --onenote-layout split -o "/path/to/course.onenote.zip" --json

# Batch convert a folder (auto-detects all 5 formats)
inkbridge batch "/path/to/input_dir" --to onenote -o "/path/to/output_dir" --recursive --json

# Verify structural integrity
inkbridge verify "/path/to/output.onenote.zip" --json
```

## OneNote Notes
- On macOS/Linux, export a `.onenote.zip` kit; extract on Windows and run `Import.cmd` to create a local `.one` section in desktop OneNote (or output `.one` directly on Windows).
- `.onenote.zip` kits and OneNote 2013 Page XML files can also be read back directly and converted to `.hinote`, `.goodnotes`, `.in`, or `.note` with strokes, pressure, colors, and images preserved.
- Preserve original source notebooks and write conversions to a separate output path (on this Mac, `/Volumes/macu/StarNote转换结果/` or `/Volumes/macu/笔记转换归档/`).
