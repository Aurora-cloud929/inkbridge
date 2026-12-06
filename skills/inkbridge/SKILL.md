---
name: inkbridge
description: >
  Convert editable handwriting notebooks across Huawei Notes (.hinote),
  GoodNotes 6 (.goodnotes), Notein (.in), and StarNote (.note) in all 12
  directions, preserving editable vector strokes (with pressure on hinote,
  goodnotes, and notein), native editable floating images, and lossless vector
  PDF page backgrounds. Use whenever the user asks to convert, inspect, verify,
  or batch-migrate .hinote, .goodnotes, .in, or .note notebook files.
---

# InkBridge — Universal Handwriting Notebook Converter Skill

Use `inkbridge` to inspect, convert, batch-convert, and verify handwriting notebooks across **Huawei Notes (`.hinote`)**, **GoodNotes 6 (`.goodnotes`)**, **Notein 一笔记 (`.in`)**, and **StarNote (`.note`)** in all 12 directions.

## Supported 12-Way Fidelity Matrix

| Source → Target | Vector Strokes | Native Editable Images | Lossless Vector PDF Backgrounds |
| --- | :---: | :---: | :---: |
| `.hinote` ↔ `.goodnotes` | Yes (with pressure) | Yes | Yes |
| `.hinote` ↔ `.in` | Yes (with pressure) | Yes | Yes |
| `.goodnotes` ↔ `.in` | Yes (with pressure) | Yes | Yes |
| `.hinote` / `.goodnotes` / `.in` ↔ `.note` | Yes (uniform nominal pressure*) | Yes | Yes |

\* StarNote `.note` point records use an opaque fourth field (`f4`); strokes remain fully native & lasso-editable, but pressure variation is not preserved across `.note` conversions and images/ink occupy fixed layers (layer 0 / layer 1).

## Prerequisites & Resolution

Check if `inkbridge` is installed on `PATH`:

```bash
command -v inkbridge || python3 -m inkbridge --version
```

If not installed yet, install from the cloned repository:

```bash
pip install -e .
# or without installing into system site-packages:
PYTHONPATH=src python3 -m inkbridge --version
```

## Standard Commands (Always Prefer `--json` for Agents)

### 1. Inspect a Notebook Before Converting
```bash
inkbridge inspect "/path/to/note.hinote" --json
```
Returns format, title, page count, PDF background count, stroke/point count, image count, and warnings.

### 2. Convert a Single Notebook
```bash
# Huawei Notes -> GoodNotes 6
inkbridge convert "/path/to/note.hinote" --to goodnotes -o "/path/to/note.goodnotes" --json

# GoodNotes 6 -> Notein
inkbridge convert "/path/to/note.goodnotes" --to notein -o "/path/to/note.in" --json

# Notein -> StarNote
inkbridge convert "/path/to/note.in" --to starnote -o "/path/to/note.note" --json

# StarNote -> Huawei Notes
inkbridge convert "/path/to/note.note" --to hinote -o "/path/to/note.hinote" --json
```

Useful flags:
- `--to hinote|goodnotes|notein|starnote` (aliases accepted: `huawei`, `gn`, `in`, `note`, `boox`, `onyx`)
- `-o / --output <path>` (defaults to same directory with target extension)
- `--title "Custom Title"` (override document title)
- `--pages "1,3-5"` (1-based page subset)
- `--stroke-mode vector|ballpoint` (GoodNotes only; default `vector`, preserves pressure)
- `--image-mode native|pdf` (GoodNotes only; default `native`, keeps images editable)
- `--starnote-page-mode source|a4-fit` (StarNote target only; default `source`)
- `--starnote-pressure truth|experimental` (StarNote target only; default `truth`)
- `--no-verify` (skip post-write integrity check; omit by default so verification always runs)

### 3. Batch Convert a Folder
```bash
inkbridge batch "/path/to/input_dir" --to goodnotes -o "/path/to/output_dir" --recursive --json
```

### 4. Verify Structural Integrity
```bash
inkbridge verify "/path/to/output.goodnotes" --json
inkbridge verify "/path/to/output.in" --json
inkbridge verify "/path/to/output.hinote" --json
inkbridge verify "/path/to/output.note" --json
```

## Exit Codes
- `0`: Success (and post-write verification passed).
- `1`: Fatal error (invalid file, missing dependency, verification failure).
- `2`: Batch command completed with one or more failed files (inspect `items` in JSON output).

## Agent Best Practices
1. Always pass `--json` so you can parse `ok`, `output_path`, `stats`, `verify`, and `warnings` deterministically.
2. Never overwrite original user notebooks in place unless explicitly instructed; write to a distinct output path or directory.
3. After `convert`, inspect `verify.ok` and `warnings` in the JSON response before reporting success to the user.
4. For large multi-hundred-page PDF notebooks, allow extra time for `pypdf` vector imposition (typically a few seconds per 100 pages).
