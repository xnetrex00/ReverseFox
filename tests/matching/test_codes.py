import pytest

from sourcefinder.matching import codes


@pytest.mark.parametrize(
    "value", ["4006381333931", "4006381 333931", "04006381333931", "4006381-333931"]
)
def test_valid_gtin_in_any_notation(value):
    assert codes.trusted_gtin(value) == "04006381333931"


@pytest.mark.parametrize(
    "value",
    [
        "4006381333932",
        "Nicht zutreffend",
        "",
        None,
        "0000000000000",
        "1234567890128",
        "2000000000008",
        "12345",
        "9999999999994",
    ],
)
def test_untrustworthy_gtin(value):
    assert codes.trusted_gtin(value) is None


def test_isbn10_equals_isbn13():
    assert codes.trusted_gtin("3-16-148410-X") == codes.trusted_gtin("9783161484100")


def test_upc_that_lost_its_leading_zero():
    assert codes.trusted_gtin("36000291452") == codes.trusted_gtin("036000291452")


def test_gtins_from_attributes():
    found = codes.collect_gtins(
        ("Nicht zutreffend",), {"EAN": "4006381333931", "Farbe": "4006381333931"}
    )
    assert found == {"04006381333931"}


@pytest.mark.parametrize(
    ("value", "expected"),
    [("GSR 12V-15", "GSR12V15"), ("Nicht zutreffend", None), ("Schwarz", None), ("k.A.", None)],
)
def test_part_number(value, expected):
    assert codes.normalize_part_number(value) == expected


@pytest.mark.parametrize(
    "value", ["Markenlos", "Ohne Markenzeichen", "No Name", "", "Nicht zutreffend"]
)
def test_unbranded_is_not_a_brand(value):
    assert codes.normalize_brand(value) is None


def test_brand_spellings():
    a, b = codes.normalize_brand("Bosch"), codes.normalize_brand("BOSCH Professional")
    assert a and b and codes.same_brand(a, b)
    assert codes.normalize_brand("Samsung Electronics GmbH") == "samsung"
    assert not codes.same_brand("bosch", "makita")
