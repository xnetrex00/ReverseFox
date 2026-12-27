import pytest

from sourcefinder.interfaces import InvalidResponse, ListingProvider, SellerNotFound
from sourcefinder.models import PartitionStatus
from sourcefinder.providers.csv_import import CsvListingProvider


async def scan(path, resume=()):
    provider = CsvListingProvider()
    listings, parts = [], []
    async for page, part in provider.discover(await provider.resolve_seller(str(path)), resume):
        listings.append(page)
        parts.append(part)
    return listings, parts


async def test_german_excel_file(tmp_path):
    path = tmp_path / "Shop Müller.csv"
    path.write_bytes(
        "Titel;EAN;Marke;Größe;Preis;Bild-URL;Link;Menge;Packungsgröße;Zustand\r\n"
        '"Topf; groß";4006381333931, 40063813;Häfner;24 cm;1.234,50 €;'
        "https://x.de/a.jpg|https://x.de/b.jpg;https://www.ebay.de/itm/110000000001;999;10er;Neu\r\n"
        ";1;;;;;;;;\r\n"
        "Nur Titel;;;;;http://unsicher.de/a.jpg;;;;\r\n".encode("cp1252")
    )
    assert isinstance(CsvListingProvider(), ListingProvider)
    ((pot, bare),), (part,) = await scan(path)
    assert (pot.listing_id, pot.title, pot.seller) == ("110000000001", "Topf; groß", "Shop Müller")
    assert pot.gtins == ("4006381333931", "40063813")
    assert (pot.brand, pot.size, pot.price, pot.quantity) == ("Häfner", "24 cm", 1234.5, 10)
    assert len(pot.image_urls) == 2
    assert pot.attributes == {"Menge": "999", "Zustand": "Neu"}
    assert bare.listing_id.startswith("csv-") and bare.quantity is None and not bare.image_urls
    assert (part.status, part.expected, part.retrieved) == (PartitionStatus.COMPLETE, 2, 2)


async def test_large_file_resumes(tmp_path):
    path = tmp_path / "a.csv"
    path.write_text("title,id\n" + "".join(f"Artikel {n},{n}\n" for n in range(1000)), "utf-8")
    pages, parts = await scan(path)
    assert [len(p) for p in pages] == [200, 200, 200, 200, 200, 0]
    rest, again = await scan(path, [parts[2]])
    assert [x.listing_id for p in rest for x in p] == [str(n) for n in range(600, 1000)]
    assert again[-1].retrieved == 1000
    assert await scan(path, [parts[-1]]) == ([], [])


async def test_bad_files(tmp_path):
    with pytest.raises(SellerNotFound):
        await scan(tmp_path / "fehlt.csv")
    path = tmp_path / "a.csv"
    for text in ("", "ean;brand\n1;2\n"):
        path.write_text(text)
        with pytest.raises(InvalidResponse, match="no title column"):
            await scan(path)
