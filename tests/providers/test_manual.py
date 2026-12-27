from urllib.parse import parse_qs, urlsplit

import pytest

from sourcefinder.models import Listing
from sourcefinder.providers import asin_from_clipboard, manual_search_links


def test_search_links():
    picture = "https://i.ebayimg.com/images/g/a/s-l1600.jpg"
    listing = Listing(
        "1", "s", "✅ NEU & OVP Bosch GSR 12V-15 2x 2,0Ah TOP!", image_urls=(picture,),
        gtins=("Nicht zutreffend", "4006381333931"),
    )  # fmt: skip
    links = dict(manual_search_links(listing))
    assert list(links) == ["Google Lens", "Amazon.de (EAN)", "Amazon.de"]
    assert parse_qs(urlsplit(links["Google Lens"]).query)["url"] == [picture]
    assert links["Amazon.de (EAN)"].endswith("k=4006381333931")
    query = parse_qs(urlsplit(links["Amazon.de"]).query)["k"]
    assert query == ["Bosch GSR 12V-15 2x 2,0Ah"]
    assert [name for name, _ in manual_search_links(Listing("1", "s", "NEU"))] == ["Amazon.de"]


@pytest.mark.parametrize(
    ("text", "asin"),
    [
        ("https://www.amazon.de/Bosch-GSR/dp/B07ABCDEF1/ref=sr_1_1?tag=x-21", "B07ABCDEF1"),
        ("Bosch GSR https://www.amazon.de/dp/B07ABCDEF1\n", "B07ABCDEF1"),
        ("b07abcdef1", None),
        ("B07ABCDEF1", "B07ABCDEF1"),
        ("https://www.google.com/url?sa=t&url=https%3A%2F%2Fwww.amazon.de%2Fdp%2FB07ABCDEF1&v=1",
         "B07ABCDEF1"),
        ("https://www.google.evil.com/url?url=https%3A%2F%2Fwww.amazon.de%2Fdp%2FB07ABCDEF1", None),
        ("https://www.amazon.de/dp/B07ABCDEF1 https://www.amazon.de/dp/B07ABCDEF2", None),
        ("https://www.amazon.com/dp/B07ABCDEF1", None),
        ("https://amzn.eu/d/abc1234", None),
        ("https://www.amazon.de/s?k=bosch", None),
        ("http://[bad", None),
        ("", None),
    ],
)  # fmt: skip
def test_asin_from_clipboard(text, asin):
    assert asin_from_clipboard(text) == asin
