# ruff: noqa: E501
import pytest

from sourcefinder.matching.queries import build_queries
from sourcefinder.models import Listing


def queries(title, **fields):
    return build_queries(Listing(listing_id="1", seller="s", title=title, **fields))


def test_sales_phrases_are_removed():
    assert (
        queries("NEU & OVP Sony WH-1000XM4 Kopfhörer schwarz ✅ Blitzversand")[0]
        == "Sony WH-1000XM4 Kopfhörer schwarz"
    )


@pytest.mark.parametrize("part", ["140 x 200 cm", "2 Stück", "anthrazit", "Spannbettlaken"])
def test_first_query_names_the_variant(part):
    title = "Spannbettlaken 140 x 200 cm 100% Baumwolle anthrazit 2 Stück Jersey Spannbetttuch hochwertige Qualität weich"
    assert part in queries(title)[0]


def test_brand_and_part_number_fields_are_used():
    found = queries("Akkuschrauber blau", brand="Bosch", mpn="06019F6000")
    assert found[0] == "Bosch Akkuschrauber blau 06019F6000"
    assert found[1] == "Bosch 06019F6000"


def test_placeholders_are_not_searched():
    assert queries("Wandregal Eiche", brand="Markenlos", mpn="Nicht zutreffend") == [
        "Wandregal Eiche"
    ]


def test_queries_are_short_and_unique():
    found = queries(
        "Hülle für Samsung Galaxy S21 FE 5G Schutzhülle Case Cover Silikon Tasche Handyhülle schwarz matt slim"
    )
    assert len(found) == len(set(found))
    assert all(len(q.split()) <= 12 for q in found)


def test_empty_title():
    assert queries("") == []
    assert queries("✅ NEU ✅") == []
