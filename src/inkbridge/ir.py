"""
Unified Editable Intermediate Representation (IR) for InkBridge.

All 4 notebook formats — Huawei Notes (.hinote), GoodNotes 6 (.goodnotes),
Notein (.in), and StarNote (.note) — decode into and encode from this single
IR, enabling all 12 bidirectional conversion paths while preserving:
  - Pressure-sensitive vector handwriting strokes (fully editable across all 4 formats)
  - Native floating images (position, size, rotation, z-order)
  - Lossless vector PDF page backgrounds (aspect-fit aligned with strokes)
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple


@dataclass
class StrokePoint:
    """Single sample point along a handwriting stroke in page canvas units."""
    x: float
    y: float
    pressure: float = 0.75  # normalized [0.05, 1.5], ~0.75 nominal


@dataclass
class Stroke:
    """Editable pressure-sensitive vector handwriting stroke."""
    points: List[StrokePoint]
    width: float                              # nominal brush width in page canvas units
    rgba: Tuple[float, float, float, float]   # (r, g, b, a) in [0.0, 1.0]
    pen_type: str = "fountain"                # "fountain" | "ballpoint" | "highlighter"
    created_ms: int = 0


@dataclass
class ImageElement:
    """Native movable/resizable/rotatable floating image on a page."""
    filename: str
    data: bytes
    x: float           # top-left X in page canvas units (unrotated frame)
    y: float           # top-left Y in page canvas units (unrotated frame)
    w: float           # width in page canvas units
    h: float           # height in page canvas units
    angle_rad: float = 0.0  # clockwise rotation in radians
    z_order: int = 0


@dataclass
class PdfBackground:
    """Reference to a lossless vector PDF page used as page background."""
    pdf_id: str        # key in NoteDocument.pdf_attachments
    page_index: int    # 0-based page index inside that PDF


@dataclass
class NotePage:
    """Single notebook page in canonical top-left origin coordinates."""
    page_number: int
    width: float                                       # canvas width (arbitrary consistent units)
    height: float                                      # canvas height (arbitrary consistent units)
    bg_rgb: Tuple[float, float, float] = (1.0, 1.0, 1.0)
    strokes: List[Stroke] = field(default_factory=list)
    images: List[ImageElement] = field(default_factory=list)
    pdf_bg: Optional[PdfBackground] = None
    bg_image: Optional[ImageElement] = None            # full-page background image (e.g., Notein LocalUriPaperTheme)
    thumbnail: Optional[bytes] = None

    @property
    def is_landscape(self) -> bool:
        return self.width >= self.height


@dataclass
class NoteDocument:
    """Complete multi-page notebook document."""
    title: str
    pages: List[NotePage] = field(default_factory=list)
    pdf_attachments: Dict[str, bytes] = field(default_factory=dict)
    source_format: str = ""
    source_note_id: str = ""
    warnings: List[str] = field(default_factory=list)
