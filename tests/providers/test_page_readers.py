import importlib.util
import time
from pathlib import Path

import pytest

from sourcefinder.interfaces import InvalidResponse
from sourcefinder.models import VERSIONS, Listing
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
    assert amazon.read_results(html.AMAZON_NOTHING, "x", for_code=True) == []
    empty = '<div class="s-no-outline"><span>Keine Ergebnisse für</span> x</div>'
    assert amazon.read_results(empty, "x") == []
    with pytest.raises(InvalidResponse):
        amazon.read_results("<html><body>Neues Layout</body></html>", "x")


@pytest.mark.parametrize(
    ("label", "choice"),
    [
        ("Optionen: 2 Größen", {VERSIONS: "Größe"}),
        ("Options: 12 sizes", {VERSIONS: "Größe"}),
        ("Optionen: 3 Farben", {}),
        ("Optionen: 1 Größe", {}),
    ],
)
def test_amazon_results_with_several_sizes(label, choice):
    page = f"""<div data-component-type="s-search-result" data-asin="B07ABCDEF1"><h2>Kabel</h2>
    <span class="s-variation-options-text"><a class="s-variation-options-link"
    aria-label="{label}">x</a></span></div>"""
    assert amazon.read_results(page, "x")[0].attributes == choice


def test_lens_results():
    page = lens.read_results(html.LENS_PAGE, "x")
    first, second = page.products
    assert page.hidden == []
    assert (first.asin, first.title) == ("B07ABCDEF1", "Bosch Professional GSR 12V-15 Akku ...")
    assert first.image_urls == ()
    assert (second.asin, second.title) == ("B07ABCDEF2", "Schrauber Set")
    assert second.image_urls == ("https://encrypted-tbn0.gstatic.com/images?q=tbn:1",)


def test_lens_results_behind_links_of_google():
    page = lens.read_results(html.LENS_HIDDEN_PAGE, "x")
    assert page.products == []
    assert [(r.link, r.title) for r in page.hidden] == [
        ("/goto?url=CAES2", "Bosch Professional Akkuschrauber GSR ..."),
        ("https://www.google.com/goto?url=CAES4", "Bosch Schrauber"),
        ("/goto?url=CAES5", "Drittes Angebot"),
    ]


def test_lens_results_in_the_scripts_of_the_page():
    first, second = lens.read_results(html.LENS_SCRIPT_PAGE, "x").products
    assert (first.asin, first.title) == ("B07ABCDEF1", "Bosch GSR 12V-15 & Koffer")
    assert first.image_urls == (
        "https://m.media-amazon.com/images/I/71x.jpg",
        "https://encrypted-tbn0.gstatic.com/images?q=tbn:1",
    )
    assert (second.asin, second.title) == ("B07ABCDEF2", "Bosch GSR 18V Akkuschrauber")
    assert second.image_urls[0] == "https://m.media-amazon.com/images/I/72x.jpg"
    assert first.by_picture and second.by_picture


def test_lens_without_results_is_not_the_same_as_an_unknown_page():
    assert lens.read_results(html.LENS_EMPTY_PAGE, "x").products == []
    with pytest.raises(InvalidResponse):
        lens.read_results("<html><body>Neues Layout</body></html>", "x")


def test_amazon_product_page():
    product = amazon.read_product(html.AMAZON_PRODUCT_PAGE, "B07ABCDEF1", "x")
    assert product.title == "Bosch Professional 12V System Akkuschrauber GSR 12V-15"
    assert (product.brand, product.model, product.color) == (
        "Bosch Professional", "0601868109", "Blau",
    )  # fmt: skip
    assert product.gtins == ("4006381333931",)
    assert product.image_urls == ("https://m.media-amazon.com/images/I/71abc.jpg",)


def test_full_page_is_read_quickly():
    filler = "<div><div><span>x</span></div></div>" * 60
    cards = "".join(html.card(A + n, f"Artikel {n}", extra=filler) for n in range(240))
    page = html.search_page(cards, total="10.000+")
    start = time.perf_counter()
    result = read_shop_page(page)
    print(f"240 products, {len(page) / 1e6:.1f} MB: {time.perf_counter() - start:.2f} s")
    assert (len(result.listings), result.total) == (240, 10000)
    assert time.perf_counter() - start < 10
