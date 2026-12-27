import pytest

from sourcefinder.matching.text import parse, parse_number


@pytest.mark.parametrize(
    ("title", "counts"),
    [
        ("Batterien AA 10er Pack", {10}),
        ("Batterien 10 Stück", {10}),
        ("10er Pack (10 Stück) Batterien", {10}),
        ("2x Ladekabel", {2}),
        ("6 x 1,5 L Wasser", {6}),
        ("6x500ml Shampoo", {6}),
        ("Doppelpack Zahnbürsten", {2}),
        ("Pack of 4 bulbs", {4}),
        ("Set of 6 glasses", {6}),
        ("20-teiliges Besteckset", {20}),
        ("2x 10 Stück Haken", {20}),
        ("1.000 Stück Kabelbinder", {1000}),
        ("Kabelbinder (x5)", {5}),
        ("Teppich 120 x 170 cm", set()),
        ("TV mit 3x HDMI", set()),
        ("Kamera 10x Zoom", set()),
        ("80er Jahre Lampe", set()),
        ("Kabel 2x3m", set()),
    ],
)
def test_pack_counts(title, counts):
    assert parse(title).counts == counts


@pytest.mark.parametrize(
    ("title", "kind", "values"),
    [
        ("Powerbank 10.000 mAh", "charge", {10000}),
        ("Powerbank 10Ah", "charge", {10000}),
        ("Kabel 1,5m", "length", {1500}),
        ("Festplatte 2TB", "storage", {2000}),
        ("Flasche 0,75 l", "volume", {750}),
        ("Flasche 750ml", "volume", {750}),
        ('Monitor 27"', "inch", {27}),
        ("Monitor 27 Zoll", "inch", {27}),
        ("Kaffee 1 kg", "mass", {1000}),
        ("LED 9W 2700K", "kelvin", {2700}),
    ],
)
def test_measurements(title, kind, values):
    assert parse(title).measures[kind] == values


def test_resolution_is_no_temperature():
    assert "kelvin" not in parse("TV 4K").measures


@pytest.mark.parametrize(
    ("title", "sizes"),
    [
        ("T-Shirt XXL", {"2xl"}),
        ("T-Shirt 2XL", {"2xl"}),
        ("Schuhe Gr. 42,5", {"42.5"}),
        ("Schuhe EU 42", {"42"}),
        ("Hundebett M Rot", {"m"}),
        ("Jeans W32 L34", {"w32l34"}),
        ("Socken Größe 39-42", {"39-42"}),
        ("Eimer 5 L", set()),
    ],
)
def test_sizes(title, sizes):
    assert parse(title).sizes == sizes


def test_models_and_numbers():
    assert "WH1000XM4" in parse("Sony WH-1000XM4 Kopfhörer").models
    assert "GSR12V15" in parse("Bosch GSR 12V-15 Schrauber").joined
    assert parse("Apple iPhone 15 Pro").numbers == {"15": {"iphone"}}
    assert parse("Apple iPhone 15 Pro").editions == {"pro"}


def test_compatible_device_is_not_the_product():
    facts = parse("Hülle für Samsung Galaxy S21, schwarz")
    assert facts.target_numbers.keys() == {"s21"} and not facts.numbers and not facts.brands


def test_standards_are_no_models():
    facts = parse("LED Lampe E27 IP65 DDR4 USB-C")
    assert not facts.models
    assert facts.codes["lamp base"] == {"e27"} and facts.codes["protection"] == {"65"}


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("1,5", 1.5),
        ("1.5", 1.5),
        ("10.000", 10000),
        ("10,000", 10000),
        ("1.234,5", 1234.5),
        ("0,750", 0.75),
    ],
)
def test_parse_number(text, value):
    assert parse_number(text) == value


@pytest.mark.parametrize(
    "text", ["", "   ", "🎉🎉", "x" * 5000, "1" * 400, "((((", "\x00\ufffd", "½ ² ³ ﬁ"]
)
def test_strange_titles_do_not_fail(text):
    parse(text)
