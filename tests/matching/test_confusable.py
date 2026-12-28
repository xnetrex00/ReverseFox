"""Versions of a product that share its picture, and what tells them apart."""

import pytest
from confusable_titles import MIXED_UP, SAME
from test_same_picture import judge

from sourcefinder.matching.compare import Level, compare
from sourcefinder.matching.facts import describe
from sourcefinder.matching.text import parse
from sourcefinder.models import VERSIONS, Candidate, Listing, MatchStatus


@pytest.mark.parametrize(("one", "other"), MIXED_UP)
def test_two_versions_with_the_same_picture_are_never_exact(one, other):
    for ebay, amazon in ((one, other), (other, one)):
        result = judge(ebay, amazon)
        assert result.status is not MatchStatus.EXACT, (ebay, amazon, result.evidence)


@pytest.mark.parametrize(("ebay", "amazon"), SAME)
def test_the_same_product_in_other_words_is_exact(ebay, amazon):
    result = judge(ebay, amazon)
    assert result.status is MatchStatus.EXACT, result.evidence


def checks(ebay, amazon):
    found = compare(describe(Listing("1", "s", ebay)), describe(Candidate("B000000001", amazon)))
    return {c.kind: c for c in found if c.level is not Level.INFO}


@pytest.mark.parametrize(
    ("ebay", "amazon", "kind"),
    [
        ("Hülle für iPhone 13", "Hülle für iPhone 13 Pro", "target"),
        ("Handyhülle iPhone 13", "Handyhülle für iPhone 13 Pro", "target"),
        ("Spannbettlaken King Size weiß", "Spannbettlaken Queen Size weiß", "variant"),
        ("LED Lampe dimmbar E27", "LED Lampe nicht dimmbar E27", "variant"),
        ("Ladekabel Typ C schwarz", "Ladekabel Typ D schwarz", "variant"),
        ("Teppich Flur hellgrau", "Teppich Flur dunkelgrau", "variant"),
        ("HDMI auf VGA Adapter", "VGA auf HDMI Adapter", "variant"),
        ("Sofa Oslo 190 cm breit, Leinen", "Sofa Oslo 190 cm breit, Taube", "swapped"),
        ("Schleifpapier P120", "Schleifpapier P80", "number"),
        ("Ring Silber Princess Cut", "Ring Silber Princess Cut, Größe 6", "size"),
        ("Windeln Premium", "Windeln Premium, Size 4", "size"),
        ("Sandale Riemchen silber", "Sandale Riemchen silber, (6,5 M) US", "size"),
        ("Baby Body 0-3 Monate", "Baby Body 3-6 Monate", "size"),
        ("Dekokissen 50x50 nur Bezug", "Dekokissen 50x50 Bezug und Einsatz", "variant"),
        ("Kaffee Crema 1 kg", "Kaffee Crema 1 kg, ganze Bohnen", "variant"),
        ("Medizinball grün 10 Pound", "Medizinball grün 15 Pound", "measure"),
        ("Waschmittel Color", "Waschmittel Color 100 Waschgänge", "quantity"),
        ("Rucksack Oslo schwarz", "Rucksack Oslo dunkelblau", "color"),
    ],
)
def test_what_tells_two_versions_apart(ebay, amazon, kind):
    assert kind in checks(ebay, amazon)


def test_a_listing_that_says_more_than_amazon_is_an_open_question():
    amazon = "Wandleuchte Nordlicht"
    assert "wording" in checks("Wandleuchte Bewegungsmelder Solar Garten Terrasse", amazon)
    assert "wording" not in checks("Wandleuchte Nordlicht Flur", amazon)


@pytest.mark.parametrize(
    ("title", "sizes"),
    [
        ("Damenring Silber, 54", {"54"}),
        ("Regal, 88,9 cm breit", set()),
        ("Tisch, 120, 75 cm", {"120"}),
        ("Bausteine Größe 6 Jahre", set()),
        ("Ring Größe 6 mm", set()),
        ("Ring Größe 6", {"6"}),
    ],
)
def test_a_number_after_a_comma_is_a_size_only_by_itself(title, sizes):
    assert parse(title).sizes <= sizes


CHOICE = "Wandleuchte Nordlicht rund Flur"


@pytest.mark.parametrize(
    ("fields", "status"),
    [
        ({}, MatchStatus.EXACT),
        # Its own page would say what can be chosen. Only the colour is in the picture.
        ({"variation_id": "7"}, MatchStatus.REVIEW),
        ({"variation_id": "7", "enriched": True}, MatchStatus.EXACT),
        ({"attributes": {VERSIONS: "Größe"}, "enriched": True}, MatchStatus.REVIEW),
        ({"attributes": {VERSIONS: "Farbe"}, "enriched": True}, MatchStatus.EXACT),
    ],
)
def test_a_listing_with_versions_needs_its_own_page(fields, status):
    result = judge(CHOICE, CHOICE, **fields)
    assert result.status is status, result.evidence
    assert result.ask_listing is (fields == {"variation_id": "7"})
