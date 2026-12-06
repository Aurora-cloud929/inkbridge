"""Small protobuf-field helpers shared by the StarNote adapter."""

from __future__ import annotations

import json
from typing import Any, Iterable, Optional, Tuple

from .proto import ProtoField


def value(fields: Iterable[ProtoField], number: int, default: Any = None) -> Any:
    """First value of a given field number, or ``default``."""
    return next((f.value for f in fields if f.number == number), default)


def setf(fields: Iterable[ProtoField], number: int, wire: int, val: Any) -> Tuple[ProtoField, ...]:
    """Replace a field in place, or append it when absent (order is preserved)."""
    fields = tuple(fields)
    replacement = ProtoField(number, wire, val)
    if any(f.number == number for f in fields):
        return tuple(replacement if f.number == number else f for f in fields)
    return fields + (replacement,)


def drop(fields: Iterable[ProtoField], *numbers: int) -> Tuple[ProtoField, ...]:
    """Remove every occurrence of the given field numbers."""
    return tuple(f for f in fields if f.number not in numbers)


def jb(obj: Any) -> bytes:
    """Deterministic compact JSON bytes, as embedded in StarNote metadata."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode()


def rect(width: float, height: float) -> dict:
    """Origin-anchored rectangle in StarNote's JSON shape."""
    return dict(bottom=float(height), empty=False, left=0.0,
                right=float(width), top=0.0)
