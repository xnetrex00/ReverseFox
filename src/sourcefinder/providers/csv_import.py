"""Listings from a CSV file: for tests, other authorized sources and hand-made lists.

Only a title column is required. Column names are accepted in German and English; unknown
columns are kept as attributes. Comma, semicolon and tab all work.
"""

from __future__ import annotations

import csv
import hashlib
import io
import re
from collections.abc import AsyncIterator, Iterator, Sequence
from dataclasses import replace
from pathlib import Path

from ..interfaces import InvalidResponse, SellerNotFound
from ..models import DataPolicy, Listing, Partition, PartitionStatus, Usage
from .text import parse_price, squeeze

PAGE_SIZE = 200
MAX_IMAGES = 12

_COLUMNS = {
    "listing_id": "listing_id item_id itemid id artikelnummer ebay_artikelnummer angebotsnummer",
    "title": "title titel name produktname artikelbezeichnung bezeichnung ebay_title",
    "url": "url link ebay_url item_url listing_url angebotslink",
    "images": "image images image_url image_urls bild bilder bild_url picture_url",
    "gtins": "gtin gtins ean eans upc isbn ean_gtin barcode",
    "brand": "brand marke hersteller manufacturer",
    "mpn": "mpn herstellernummer part_number partnumber teilenummer",
    "model": "model modell modellnummer model_number",
    "description": "description beschreibung",
    "color": "color colour farbe",
    "size": "size größe groesse",
    "dimensions": "dimensions abmessungen maße masse",
    # Not "quantity" or "menge": in eBay exports that is the stock.
    "quantity": "pack_quantity pack_size packgröße packungsgröße stück_pro_packung units",
    "category": "category kategorie",
    "price": "price preis",
    "currency": "currency währung",
    "seller": "seller verkäufer shop store",
}
_FIELD_OF = {alias: name for name, aliases in _COLUMNS.items() for alias in aliases.split()}
_ITEM_URL = re.compile(r"/itm/(?:[^/?#]*/)?(\d{9,14})")


def _key(header: str) -> str:
    return re.sub(r"[^\w]+", "_", header.strip().lower()).strip("_")


def _find(name: str) -> Path:
    path = Path(name).expanduser().absolute()
    if not path.is_file():
        raise SellerNotFound(f"File not found: {path.name}")
    return path


def _open_text(path: Path) -> io.TextIOWrapper:
    """UTF-8, or the Windows code page that German Excel writes."""
    try:
        with path.open("rb") as raw:
            while chunk := raw.read(1 << 20):
                # A character may be cut at the end of a chunk.
                chunk += raw.readline()
                chunk.decode("utf-8")
        encoding = "utf-8-sig"
    except UnicodeDecodeError:
        encoding = "cp1252"
    except OSError as exc:
        raise InvalidResponse(f"{path.name} could not be read: {exc.strerror}") from exc
    return path.open(encoding=encoding, errors="replace", newline="")


def _rows(path: Path) -> Iterator[dict[str, str]]:
    """Rows as field name -> value. Unknown columns keep their header with a "+" in front."""
    with _open_text(path) as file:
        header_line = file.readline()
        file.seek(0)
        delimiter = max(";\t,", key=header_line.count)
        csv.field_size_limit(10_000_000)
        reader = csv.reader(file, delimiter=delimiter)
        header = next(reader, [])
        fields = [_FIELD_OF.get(_key(name)) or "+" + squeeze(name) for name in header]
        if "title" not in fields:
            raise InvalidResponse(
                f"{path.name} has no title column. The first line must name the columns, "
                "for example: title;ean;brand;image_url"
            )
        try:
            for values in reader:
                row: dict[str, str] = {}
                for name, value in zip(fields, values, strict=False):
                    if value.strip() and name not in row:
                        row[name] = value.strip()
                yield row
        except csv.Error as exc:
            raise InvalidResponse(f"{path.name}, line {reader.line_num}: {exc}") from exc


def _listing(row: dict[str, str], default_seller: str) -> Listing | None:
    title = squeeze(row.get("title"))
    if not title:
        return None
    url = row.get("url", "")
    in_url = _ITEM_URL.search(url)
    listing_id = row.get("listing_id") or (in_url[1] if in_url else "")
    if not listing_id:
        # The same row must get the same id when the file is read again.
        content = "\x1f".join(f"{k}={row[k]}" for k in sorted(row))
        listing_id = "csv-" + hashlib.sha256(content.encode()).hexdigest()[:16]
    images = [u for u in re.split(r"[|,;\s]+", row.get("images", "")) if u.startswith("https://")]
    quantity = re.search(r"\d+", row.get("quantity", ""))
    return Listing(
        listing_id=listing_id,
        seller=row.get("seller") or default_seller,
        title=title,
        url=url if url.startswith(("https://", "http://")) else "",
        image_urls=tuple(images[:MAX_IMAGES]),
        gtins=tuple(c for c in re.split(r"[|,;/\s]+", row.get("gtins", "")) if c.isdigit()),
        brand=row.get("brand"),
        mpn=row.get("mpn"),
        model=row.get("model"),
        description=row.get("description"),
        attributes={k[1:]: v for k, v in row.items() if k.startswith("+") and len(k) > 1},
        color=row.get("color"),
        size=row.get("size"),
        dimensions=row.get("dimensions"),
        quantity=int(quantity[0]) or None if quantity else None,
        category=row.get("category"),
        price=parse_price(row.get("price")),
        currency=row.get("currency"),
        enriched=True,
    )


class CsvListingProvider:
    name = "csv"
    enrich_batch_size = 200
    concurrency = 1

    async def resolve_seller(self, text: str) -> str:
        path = _find(text.strip().strip('"'))
        next(_rows(path), None)  # reports a missing title column right away
        return str(path)

    async def discover(
        self, seller: str, resume: Sequence[Partition] = ()
    ) -> AsyncIterator[tuple[list[Listing], Partition]]:
        path = _find(seller)
        part = next((p for p in resume if p.key == "csv"), Partition("csv"))
        if part.status is PartitionStatus.COMPLETE:
            return
        done = int(part.cursor or 0)
        retrieved = part.retrieved if done else 0
        page: list[Listing] = []
        number = 0
        for number, row in enumerate(_rows(path), start=1):
            if number <= done:
                continue
            listing = _listing(row, path.stem)
            if listing:
                page.append(listing)
            if len(page) >= PAGE_SIZE:
                retrieved += len(page)
                part = replace(part, retrieved=retrieved, cursor=str(number))
                yield page, part
                page = []
        retrieved += len(page)
        yield (
            page,
            replace(
                part,
                status=PartitionStatus.COMPLETE,
                expected=retrieved,
                retrieved=retrieved,
                cursor=str(number),
            ),
        )

    async def enrich(self, listings: Sequence[Listing]) -> list[Listing]:
        """The file already holds everything there is."""
        return list(listings)

    def usage(self) -> Usage:
        return Usage(self.name)

    def policy(self) -> DataPolicy:
        return DataPolicy()

    async def aclose(self) -> None:
        return None
