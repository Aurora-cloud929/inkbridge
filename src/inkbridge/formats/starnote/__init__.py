"""StarNote (``.note``) support for InkBridge.

StarNote is the handwriting app on Onyx Boox devices
(``com.onyx.galaxy.note``).  This package writes native, lasso-editable ink —
not rasterised images and not a flattened PDF — which the app accepts through
its own import dialog.

Status: **write-only**.  ``read_starnote`` is a stub; see its docstring for what
implementing it would take.

Typical use through the public API::

    from inkbridge.formats import read_document, write_document

    doc = read_document(Path("notes.goodnotes"))
    report = write_document(doc, Path("notes.note"), target_format="starnote")

Or directly::

    from inkbridge.formats.starnote import write_starnote
    write_starnote(doc, Path("notes.note"))

The writer starts from a metadata shell (``shell.note``, 5.4 KB, no private
content — see :mod:`inkbridge.formats.starnote.shell`).  Pass ``shell_path=`` to
supply your own export instead.
"""

from __future__ import annotations

from pathlib import Path

from ...ir import NoteDocument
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


def read_starnote(path: Path, *, page_filter=None,
                  include_images: bool = True) -> NoteDocument:
    """Read a StarNote ``.note`` archive into the unified IR.

    Not implemented yet.  The format is documented in the repository's StarNote
    notes; the missing pieces are:

    * resolving ``point/<page>/<page>#<group>#points`` blocks back into strokes
      (header, 44-byte index entries, ``16*N + 4`` blocks) — the container codec
      in :mod:`inkbridge.formats.starnote.proto` already parses this;
    * decoding the per-model protobuf in ``shape/<page>#<container>#<ms>.zip``
      (repeated field 1) for colour, width, type and layer;
    * mapping ``import_pdf`` page models back into PDF attachments, using the
      ``pageReferenceId`` xref/generation pair to locate the right page.

    None of those are blocked on unknown data — it is unbuilt, not impossible.

    Raises:
        NotImplementedError: always.
    """
    raise NotImplementedError(
        "Reading StarNote .note archives is not implemented yet. "
        "The format is write-only in this release; conversion *to* .note works. "
        "See inkbridge/formats/starnote/__init__.py for the remaining work."
    )
