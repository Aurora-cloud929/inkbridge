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

See [skills/inkbridge/SKILL.md](skills/inkbridge/SKILL.md) for the complete command reference.

Quick commands (prefer `--json`):
```bash
inkbridge inspect "<file>" --json
inkbridge convert "<file>" --to goodnotes|hinote|notein|starnote -o "<out>" --json
inkbridge batch "<dir>" --to goodnotes|hinote|notein|starnote -o "<out_dir>" --recursive --json
inkbridge verify "<file>" --json
```
