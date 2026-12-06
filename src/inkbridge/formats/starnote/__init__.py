"""StarNote (``.note``) bidirectional support for InkBridge.

StarNote is the handwriting app on Onyx Boox devices
(``com.onyx.galaxy.note``).  This package reads and writes native,
lasso-editable ``.note`` archives — not rasterised images and not flattened
PDFs — so StarNote participates as a full 4th peer in InkBridge's 12-way
conversion matrix alongside Huawei Notes, GoodNotes 6, and Notein.

Typical use through the public API::

    from inkbridge import convert

    convert("notes.goodnotes", "starnote", "notes.note")
    convert("notes.note", "hinote", "notes.hinote")

Or directly::

    from inkbridge.formats.starnote import read_starnote, write_starnote
    doc = read_starnote(Path("notes.note"))
    write_starnote(doc, Path("out.note"))

The writer starts from a metadata shell (``shell.note``, 5.4 KB, no private
content — see :mod:`inkbridge.formats.starnote.shell`).  Pass ``shell_path=`` to
supply your own export instead.
"""

from __future__ import annotations

from .reader import read_starnote
from .shell import DEFAULT_SHELL, ShellError, load_shell
from .writer import WARNINGS, StarNoteWriteError, verify_starnote, write_starnote

__all__ = [
    "DEFAULT_SHELL",
    "WARNINGS",
    "load_shell",
    "ShellError",
    "StarNoteWriteError",
    "read_starnote",
    "verify_starnote",
    "write_starnote",
]
