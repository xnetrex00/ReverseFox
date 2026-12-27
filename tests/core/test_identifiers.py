import pytest

from sourcefinder.identifiers import amazon_url, asin_from_url, normalize_asin, normalize_gtin


@pytest.mark.parametrize(
    "url",
    [
        "https://www.amazon.de/dp/B08N5WRWNW",
        "https://www.amazon.de/dp/B08N5WRWNW/",
        "https://www.amazon.de/dp/B08N5WRWNW?tag=partner-21&linkCode=ogi&th=1&psc=1",
        "https://www.amazon.de/Echo-Dot-4-Gener%C3%A4t/dp/B08N5WRWNW/ref=sr_1_1?keywords=x&qid=1",
        "https://www.amazon.de/-/en/Some-Product/dp/B08N5WRWNW#customerReviews",
        "https://www.amazon.de/gp/product/B08N5WRWNW/ref=ppx_yo_dt",
        "https://www.amazon.de/gp/aw/d/B08N5WRWNW",
        "https://www.amazon.de/gp/offer-listing/B08N5WRWNW",
        "https://www.amazon.de/exec/obidos/ASIN/B08N5WRWNW/partner-21",
        "http://amazon.de/dp/b08n5wrwnw",
        "HTTPS://WWW.AMAZON.DE/dp/B08N5WRWNW",
        "amazon.de/dp/B08N5WRWNW",
        "  https://m.amazon.de/dp/B08N5WRWNW  ",
    ],
)
def test_product_urls_become_canonical(url: str) -> None:
    asin = asin_from_url(url)
    assert asin == "B08N5WRWNW"
    assert amazon_url(asin) == "https://www.amazon.de/dp/B08N5WRWNW"


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "not a url",
        "https://www.amazon.com/dp/B08N5WRWNW",  # other marketplace
        "https://www.amazon.de.evil.example/dp/B08N5WRWNW",
        "https://www.amazon.de@evil.example/dp/B08N5WRWNW",
        "https://evil.example/https://www.amazon.de/dp/B08N5WRWNW",
        "ftp://www.amazon.de/dp/B08N5WRWNW",
        "https://www.amazon.de/s?k=B08N5WRWNW",  # a search is not a product
        "https://www.amazon.de/stores/page/B08N5WRWNW",
        "https://www.amazon.de/dp/B08N5WRWN",  # too short
        "https://www.amazon.de/dp/B08N5WRWNWX",  # too long
        "https://www.amazon.de/dp/1234567890",  # not a valid ISBN
        "https://[broken/dp/B08N5WRWNW",
    ],
)
def test_other_urls_yield_no_asin(url: str | None) -> None:
    assert asin_from_url(url) is None


def test_book_asins_are_valid_isbns() -> None:
    assert normalize_asin("3551551677") == "3551551677"
    assert normalize_asin("080442957x") == "080442957X"
    assert normalize_asin("3551551678") is None


def test_invalid_asin_never_becomes_a_url() -> None:
    with pytest.raises(ValueError, match="Not an ASIN"):
        amazon_url("B08N5/../x")


def test_gtin_formats_of_one_product_are_equal() -> None:
    assert normalize_gtin("036000291452") == "00036000291452"
    assert normalize_gtin("0036000291452") == "00036000291452"
    assert normalize_gtin(" 400638-1333931 ") == "04006381333931"
    assert normalize_gtin("96385074") == "00000096385074"


@pytest.mark.parametrize(
    "code",
    [
        None,
        "",
        "Nicht zutreffend",
        "Does not apply",
        "4006381333932",  # wrong check digit
        "400638133393",
        "0000000000000",
        "2000000000008",  # made up by the shop itself
        "9900000000004",  # coupon
        "٤٠٠٦٣٨١٣٣٣٩٣١",  # not ASCII digits
    ],
)
def test_unusable_gtins_are_dropped(code: str | None) -> None:
    assert normalize_gtin(code) is None
