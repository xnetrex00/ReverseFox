import importlib.util
import time
from pathlib import Path

import pytest

from sourcefinder.interfaces import InvalidResponse
from sourcefinder.models import Listing
from sourcefinder.providers import amazon, lens
from sourcefinder.providers.ebay_pages import read_item_page, read_shop_page

_spec = importlib.util.spec_from_file_location(
    "shop_pages", Path(__file__).with_name("shop_pages.py")
)
html = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(html)

A, B, C = 110000000001, 110000000002, 110000000003


def test_search_page():
    cards = html.card(A, "Bosch GSR 12V-15 &amp; Koffer") + html.legacy_card(B, "Zweiter")
    page = read_shop_page(html.search_page(cards, total="1.480", foot=html.pagination(True)))
    first, second = page.listings
    assert (page.total, page.has_next, page.seller) == (1480, True, "demo_shop")
    assert first == Listing(
        str(A), "demo_shop", "Bosch GSR 12V-15 & Koffer", f"https://www.ebay.de/itm/{A}",
        (html.image(A, 1600),), price=1234.5, currency="EUR",
    )  # fmt: skip
    assert (second.title, second.price, second.variation_id) == ("Zweiter", 9.99, "4711")


def test_only_the_shops_fixed_price_items_count():
    cards = (
        html.card(A, "Auktion", extra="3 Gebote")
        + html.card(B, "Auktion mit Kaufoption", extra="0 Gebote Sofort-Kaufen")
        + '<li class="srp-river-answer srp-river-answer--REWRITE_START">Weitere</li>'
        + html.card(C, "Anderer Shop")
    )
    page = read_shop_page(html.search_page(cards, foot=html.pagination(False)))
    assert [item.listing_id for item in page.listings] == [str(B)]
    assert page.has_next is False


def test_store_page_and_single_item():
    page = read_shop_page(html.store_page([A, B, C]))
    assert len(page.listings) == 3 and page.has_next is None
    (only,) = read_shop_page(html.store_page([A])).listings
    assert (only.title, only.price) == (f"Artikel Nummer {A}", 12.0)
    assert read_shop_page("").listings == []


def test_item_page():
    before = Listing(
        str(A), "s", "Bosch GSR", image_urls=("https://i.ebayimg.com/images/g/Z1/s-l1600.webp",)
    )
    item = read_item_page(html.ITEM_PAGE, before)
    assert item.enriched and item.title == "Bosch GSR"
    assert item.gtins == ("4006381333931",)
    assert (item.brand, item.mpn, item.color) == ("Bosch", "0 601 868 109", "Blau")
    assert (item.quantity, item.category) == (2, "Bohrschrauber")
    assert item.attributes["EAN"] == "4006381333931, Nicht zutreffend"
    assert "Versand" not in item.attributes and "Variationen" not in item.attributes
    assert [u.split("/")[-2] for u in item.image_urls] == ["Z1", "Z2"]
    choice = '<div class="x-msku__select-box" aria-label="Farbe"></div></body>'
    assert read_item_page(html.ITEM_PAGE.replace("</body>", choice), before).attributes[
        "Variationen"
    ]
    assert read_item_page("<html><h1>Angebot beendet</h1></html>", before) == before


def test_amazon_results():
    drill, shirt, advert = amazon.read_results(html.AMAZON_PAGE, "x")
    assert (drill.asin, drill.title) == (
        "B07ABCDEF1", "Bosch Professional GSR 12V-15 Akkuschrauber, 2x 2,0Ah",
    )  # fmt: skip
    assert drill.image_urls == ("https://m.media-amazon.com/images/I/71abc.jpg",)
    assert shirt.title == "Jack & Jones Herren T-Shirt Rundhals Schwarz L"
    assert (advert.asin, advert.title) == ("B0ADVERT01", "Fremder Schrauber 18V")
    assert amazon.read_results(html.AMAZON_NOTHING, "x") == []
    with pytest.raises(InvalidResponse):
        amazon.read_results("<html><body>Neues Layout</body></html>", "x")


def test_lens_results():
    first, second = lens.read_results(html.LENS_PAGE, "x")
    assert (first.asin, first.title) == ("B07ABCDEF1", "Bosch Professional GSR 12V-15 Akku ...")
    assert first.image_urls == ()
    assert (second.asin, second.title) == ("B07ABCDEF2", "Schrauber Set")
    assert second.image_urls == ("https://encrypted-tbn0.gstatic.com/images?q=tbn:1",)
    assert lens.read_results("<html></html>", "x") == []


def test_full_page_is_read_quickly():
    filler = "<div><div><span>x</span></div></div>" * 60
    cards = "".join(html.card(A + n, f"Artikel {n}", extra=filler) for n in range(240))
    page = html.search_page(cards, total="10.000+")
    start = time.perf_counter()
    result = read_shop_page(page)
    print(f"240 products, {len(page) / 1e6:.1f} MB: {time.perf_counter() - start:.2f} s")
    assert (len(result.listings), result.total) == (240, 10000)
    assert time.perf_counter() - start < 10
