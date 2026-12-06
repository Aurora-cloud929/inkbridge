"""Loading the StarNote metadata shell.

A StarNote archive carries a good deal of scaffolding that is not documented and
not derivable from first principles (note metadata nodes, page templates, the
document model, a brush model and its point block).  Rather than guessing at it,
the writer starts from a shell: a real ``.note`` export with every private piece
removed.

``shell.note`` in this directory is such a shell.  It contains six structural
pieces and nothing else::

    <doc>/note/pb/note_info              document node
    <doc>/virtual/page/pb/<id>           one live page model
    <doc>/template/json/<page>.json      that page's template
    <doc>/virtual/doc/pb/<doc>           document model
    <doc>/shape/<page>#<c>#<t>.zip       one type-2 brush model
    <doc>/point/<page>/<page>#<g>#points one stroke block (the f4 sample)
    <doc>/extra/pb/extra                 version record

It is 5.4 KB, contains no handwriting, no images and no PDF pages.

Users may pass their own ``--starnote-shell`` export instead; it only needs to
satisfy the same six roles.
"""

from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .proto import ProtoField, parse_point_container, parse_protobuf
from .util import value

DEFAULT_SHELL = Path(__file__).with_name("shell.note")


class ShellError(ValueError):
    """The archive supplied as a shell cannot serve as a metadata template."""


@dataclass(frozen=True)
class Shell:
    """The structural pieces the writer borrows from a shell archive."""

    doc_id: str
    main: tuple            # note_info document node
    page_template: tuple   # one live page model
    template: bytes        # that page's template_json
    virtual_doc: tuple     # document model
    pen: tuple             # one type-2 brush model
    truth: object          # a point block supplying opaque f4 codes


def load_shell(path: Optional[Path] = None) -> Shell:
    """Read a shell archive and extract the six structural pieces."""
    path = Path(path) if path is not None else DEFAULT_SHELL
    if not path.is_file():
        raise ShellError(f"shell archive not found: {path}")

    with zipfile.ZipFile(path) as z:
        entries = {i.filename: z.read(i) for i in z.infolist() if not i.is_dir()}

    note_info = next((n for n in entries if n.endswith("/note/pb/note_info")), None)
    if note_info is None:
        raise ShellError("shell has no note/pb/note_info")
    doc_id = note_info.split("/")[0]

    nodes = parse_protobuf(entries[note_info])
    main = next(
        (parse_protobuf(f.value) for f in nodes
         if f.number == 1 and value(parse_protobuf(f.value), 1) == doc_id.encode()),
        None,
    )
    if main is None:
        raise ShellError("shell note_info has no node matching its document id")

    page_file = next((n for n in entries if "/virtual/page/pb/" in n), None)
    if page_file is None:
        raise ShellError("shell has no virtual/page model")
    page_models = [parse_protobuf(f.value) for f in parse_protobuf(entries[page_file])
                   if f.number == 1]
    page = next((p for p in page_models
                 if value(p, 11) == b"11000" and not value(p, 5, 0)), None)
    if page is None:
        raise ShellError("shell has no live page model (content id 11000, undeleted)")

    template_id = value(page, 1).decode()
    template = entries.get(f"{doc_id}/template/json/{template_id}.template_json")
    if template is None:
        raise ShellError("shell is missing the page template referenced by its page model")

    virtual_doc = entries.get(f"{doc_id}/virtual/doc/pb/{doc_id}")
    if virtual_doc is None:
        raise ShellError("shell is missing virtual/doc")

    pen = None
    for name, data in entries.items():
        if "/shape/" not in name or not name.endswith(".zip"):
            continue
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for member in z.namelist():
                for f in parse_protobuf(z.read(member)):
                    if f.number != 1:
                        continue
                    candidate = parse_protobuf(f.value)
                    if (value(candidate, 12) == 2 and value(candidate, 16)
                            and not value(candidate, 15, 0)):
                        pen = candidate
                        break
                if pen is not None:
                    break
        if pen is not None:
            break
    if pen is None:
        raise ShellError("shell has no live type-2 external-point brush model")

    sid = value(pen, 1).decode()
    truth = None
    for name, data in entries.items():
        if not name.endswith("#points"):
            continue
        container = parse_point_container(data)
        block = next((b for b in container.blocks if b.uuid == sid), None)
        if block is not None and block.points:
            truth = block
            break
    if truth is None:
        raise ShellError("shell brush model has no non-empty point block")

    return Shell(
        doc_id=doc_id,
        main=main,
        page_template=page,
        template=template,
        virtual_doc=parse_protobuf(virtual_doc),
        pen=pen,
        truth=truth,
    )
