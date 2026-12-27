"""What the same picture settles, and what it never does."""

from dataclasses import replace

import pytest
from test_matcher import RED, Pictures, match
from title_pairs import NOT_SETTLED_BY_A_PICTURE, SAME_PRODUCT

from sourcefinder.matching.compare import Level, compare
from sourcefinder.matching.facts import describe
from sourcefinder.models import VERSIONS, Candidate, Listing, MatchStatus

SHOP_DETAILS = {
    "Marke": "Markenlos",
    "Herstellernummer": "Nicht zutreffend",
    "Anzahl der Einheiten": "1",
    "Artikelhöhe": "30 cm",
    "Größe": "Einheitsgröße",
}


def judge(ebay, amazon, **fields):
    listing = Listing("1", "s", ebay, image_urls=("ours",), **fields)
    hit = Candidate("B000000001", amazon, ("theirs",), source="amazon_search")
    return match(Pictures(ours=RED, theirs=RED), listing, hit)


@pytest.mark.parametrize("details", [{}, SHOP_DETAILS], ids=["title only", "with item page"])
@pytest.mark.parametrize(("ebay", "amazon"), SAME_PRODUCT)
def test_missing_details_do_not_hold_back_the_same_product(ebay, amazon, details):
    result = judge(ebay, amazon, attributes=details)
    assert result.status is MatchStatus.EXACT, result.evidence


@pytest.mark.parametrize(("ebay", "amazon"), NOT_SETTLED_BY_A_PICTURE)
def test_the_same_picture_never_settles_size_count_or_version(ebay, amazon):
    for a, b in ((ebay, amazon), (amazon, ebay)):
        result = judge(a, b)
        assert result.status is not MatchStatus.EXACT, result.evidence


@pytest.mark.parametrize(
    ("ours", "theirs", "status"),
    [
        ("schwarz", "Blau", MatchStatus.NOT_FOUND),
        ("Nebula", "Blau", MatchStatus.REVIEW),
        ("Anthrazit", "Grau", MatchStatus.EXACT),
        ("Mehrfarbig", "Blau", MatchStatus.EXACT),
    ],
)
def test_the_same_picture_does_not_overrule_two_different_colours(ours, theirs, status):
    title = "Wandleuchte Nordlicht rund Flur"
    assert judge(title, f"{title} {theirs}", color=ours).status is status


@pytest.mark.parametrize(
    ("choice", "status"),
    [
        ("Farbe", MatchStatus.EXACT),
        ("Farbe, Größe", MatchStatus.REVIEW),
        ("ja", MatchStatus.REVIEW),
    ],
)
def test_offer_with_several_versions(choice, status):
    title = "Wandleuchte Nordlicht rund Flur"
    assert judge(title, title, attributes={VERSIONS: choice}).status is status


@pytest.mark.parametrize(
    ("ebay", "amazon", "minor"),
    [
        ("Handyhalterung Auto", "Handyhalterung Auto 12 cm", True),
        ("Ladekabel USB C", "Ladekabel USB C 2 m", False),
        ("Smoothie Maker", "Smoothie Maker 600 ml", True),
        ("Shampoo Kamille", "Shampoo Kamille 250 ml", False),
        ("Stehlampe Holz", "Stehlampe Holz E27", False),
        ("Smartwatch schwarz", "Smartwatch schwarz 1,8 Zoll", True),
        ("Monitor schwarz", "Monitor schwarz 24 Zoll", False),
    ],
)
def test_a_missing_measure_counts_only_for_goods_that_are_sold_by_it(ebay, amazon, minor):
    listing, candidate = Listing("1", "s", ebay), Candidate("B000000001", amazon)
    checks = compare(describe(listing), describe(candidate))
    (open_question,) = [c for c in checks if c.level is Level.BLOCK]
    assert open_question.minor is minor


def test_ean_search_with_one_hit_needs_no_brand():
    listing = Listing(
        "1", "s", "Luftpumpe Fahrrad Mini tragbar", gtins=("4006381333931",), image_urls=("ours",)
    )
    hit = Candidate(
        "B000000001",
        "Mini Luftpumpe tragbar für Fahrrad, 120 PSI, Schwarz",
        gtins=("4006381333931",),
        source="amazon_search",
    )
    assert match(Pictures(), listing, hit).status is MatchStatus.EXACT
    other = replace(hit, asin="B000000002", title="Standpumpe Fahrrad")
    assert match(Pictures(), listing, hit, other).status is not MatchStatus.EXACT
