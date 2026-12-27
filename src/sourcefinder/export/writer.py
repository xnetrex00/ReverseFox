"""Write approved ASINs as CSV, TXT or a plain ASIN list."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterable
from pathlib import Path

from ..identifiers import amazon_url, normalize_asin
from ..models import ExportFormat

CSV_HEADER = "amazon_url"


def write_links(
    path: str | Path,
    asins: Iterable[str],
    fmt: ExportFormat = ExportFormat.CSV,
    header: bool = False,
) -> list[str]:
    """Write one value per line, UTF-8, no byte order mark. Returns the ASINs written.

    Invalid and repeated ASINs are dropped here as well, whatever the caller passes. The file
    appears complete or not at all: a failed export leaves an earlier file untouched.
    ``header`` applies to CSV only. The links contain nothing that needs CSV quoting.
    """
    unique = list(dict.fromkeys(a for a in map(normalize_asin, asins) if a))
    lines = unique if fmt is ExportFormat.ASIN else [amazon_url(a) for a in unique]
    if header and fmt is ExportFormat.CSV:
        lines = [CSV_HEADER, *lines]
    target = Path(path).absolute()
    handle, tmp = tempfile.mkstemp(dir=target.parent, prefix=".sourcefinder-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as out:
            out.writelines(f"{line}\n" for line in lines)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return unique
