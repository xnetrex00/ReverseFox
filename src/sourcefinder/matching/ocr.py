# ruff: noqa: E501
"""Optional: reads pack counts and sizes printed on the pictures. Needs the ``ocr`` extra."""

from __future__ import annotations

import importlib.util
import logging
from typing import Any

from ..models import Verdict
from .compare import Check, Level
from .images import Picture
from .text import Facts, parse

log = logging.getLogger(__name__)


class TextReader:
    def __init__(self) -> None:
        from rapidocr import RapidOCR

        self._engine = RapidOCR()

    def read(self, picture: Picture) -> str:
        output: Any = self._engine(picture.work[..., ::-1])  # expects BGR
        texts, scores = output.txts or (), output.scores or ()
        return " | ".join(t for t, s in zip(texts, scores, strict=True) if s >= 0.8)

    def compare(self, ours: Picture, theirs: Picture) -> list[Check]:
        """A different count or measurement printed on otherwise equal pictures means another variant."""
        if ours.digest == theirs.digest:
            return []
        a, b = parse(self.read(ours)), parse(self.read(theirs))
        clash = _clash(a, b)
        if not clash:
            return []
        return [
            Check("print", "Text on the pictures", clash, Verdict.CONFLICT, Level.BLOCK, 0.0, -2.0)
        ]


def _clash(a: Facts, b: Facts) -> str | None:
    if a.counts and b.counts and not a.counts & b.counts:
        return f"eBay shows {sorted(a.counts)[0]} pieces, Amazon {sorted(b.counts)[0]}"
    for kind in a.measures.keys() & b.measures.keys():
        if not a.measures[kind] & b.measures[kind]:
            return f"Different {kind} printed on the packaging"
    return None


def create_reader() -> TextReader | None:
    if importlib.util.find_spec("rapidocr") is None:
        log.warning("Reading text on pictures is switched on, but the OCR package is not installed")
        return None
    try:
        return TextReader()
    except Exception as error:
        log.warning("Reading text on pictures is not available: %s", error)
        return None
