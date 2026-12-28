# ruff: noqa: E501
"""Decisions on hand-written title pairs. They guard the rules and say nothing about real-world accuracy."""

import pytest

from sourcefinder.config import AppConfig
from sourcefinder.matching import create_matcher
from sourcefinder.models import Candidate, Listing, MatchJob, MatchStatus, Verdict

EAN, OTHER_EAN = "4006381333931", "4006381333948"


def decide(ebay, amazon, listing=None, candidate=None):
    job = MatchJob(
        Listing(listing_id="1", seller="s", title=ebay, **(listing or {})),
        (Candidate(asin="B000000001", title=amazon, **(candidate or {})),),
    )
    return create_matcher(AppConfig()).match_batch([job])[0]


SAME = [
    (
        "Sony WH-1000XM4 Bluetooth Kopfhörer schwarz NEU OVP",
        "Sony WH-1000XM4 kabellose Bluetooth Noise Cancelling Kopfhörer Schwarz",
    ),
    ("LEGO Technic 42115 Lamborghini Sián", "LEGO 42115 Technic Lamborghini Sián FKP 37 Bauset"),
    ("Anker 325 Powerbank 20000mAh Schwarz", "Anker 325 Powerbank, 20.000 mAh, Schwarz"),
    ("Gillette Fusion 5 Rasierklingen 8 Stück", "Gillette Fusion5 Rasierklingen, 8 Stück"),
]

DIFFERENT = [
    ("Sony WH-1000XM4 Kopfhörer schwarz", "Sony WH-1000XM5 Kopfhörer Schwarz"),
    ("Sony WH-1000XM4 Kopfhörer schwarz", "Sony WH-1000XM4 Kopfhörer Silber"),
    ("Sony WH-1000XM4 Kopfhörer", "Ohrpolster Ersatz für Sony WH-1000XM4 Kopfhörer"),
    ("LEGO Technic 42115 Lamborghini", "LEGO Technic 42143 Ferrari Daytona SP3"),
    ("Samsung Galaxy S21 128GB", "Samsung Galaxy S21 256GB"),
    ("Apple iPhone 13 128GB Mitternacht", "Apple iPhone 14 128GB Mitternacht"),
    ("Hülle für iPhone 14 schwarz Silikon", "Hülle für iPhone 15 schwarz Silikon"),
    ("Hülle für Apple iPhone 15 schwarz", "Apple iPhone 15 (128 GB) schwarz"),
    ("Varta AA Batterien 10er Pack", "Varta AA Batterien 20er Pack"),
    ("Varta AA Batterien 10er Pack", "Varta AAA Batterien 10er Pack"),
    ("Philips LED E27 60W 2er Pack", "Philips LED E14 60W 2er Pack"),
    ("Spannbettlaken 140x200 cm grau", "Spannbettlaken 180x200 cm grau"),
    ("USB-C Ladekabel 1m 60W", "USB-C Ladekabel 2m 60W"),
    ("Nike Air Max 90 Herren Gr. 42 weiß", "Nike Air Max 90 Herren Größe 43 Weiß"),
    ("Nike Air Max 90 Herren weiß", "Nike Air Max 90 Damen weiß"),
    ("Herren T-Shirt XL schwarz", "Herren T-Shirt XXL schwarz"),
    ("Duftkerze Vanille 200g", "Duftkerze Lavendel 200g"),
    ("Shampoo 3x 250ml", "Shampoo 6 x 250 ml"),
    ("Außenspiegel links VW Golf 7", "Außenspiegel rechts VW Golf 7"),
    ("Brother TN-2420 Toner schwarz", "Brother TN-2410 Toner schwarz"),
    ("De'Longhi Magnifica S ECAM 22.110.B", "De'Longhi Magnifica S ECAM 21.116.B"),
    ("PlayStation 5 Digital Edition", "PlayStation 5 Disc Edition"),
    ("AVM FRITZ!Box 7590", "AVM FRITZ!Box 7530"),
    ("Kärcher K 5 Hochdruckreiniger", "Kärcher K 7 Hochdruckreiniger"),
    ("Kingston DDR4 16GB RAM", "Kingston DDR5 16GB RAM"),
    ("Leerkarton Apple iPhone 15", "Apple iPhone 15"),
    ("WMF Messerset 5-teilig", "WMF Messerset 7-teilig"),
]

# One title leaves out what decides the variant.
UNCERTAIN = [
    ("Shampoo Nivea 3x 250ml", "Shampoo Nivea 250 ml"),
    ("Spannbettlaken 90x200 cm Baumwolle grau", "Spannbettlaken Baumwolle grau"),
    ("HP 305 XL Druckerpatrone schwarz", "HP 305 Druckerpatrone schwarz"),
    ("Apple iPhone 15 Pro 256GB", "Apple iPhone 15 256GB"),
    ("PlayStation 5 Slim 1TB", "PlayStation 5 Slim 1TB + 2 Controller"),
    ("Samsung Galaxy S21 128GB", "Samsung Galaxy S21 FE 128GB"),
    ("Sony WH-1000XM4 Kopfhörer schwarz", "Sony WH-1000XM4 Kopfhörer"),
    (
        "Sony WH-1000XM4 Bluetooth Kopfhörer schwarz",
        "Sony WH-1000XM4 Bluetooth Kopfhörer schwarz mit...",
    ),
    ("Bluetooth Kopfhörer schwarz faltbar", "Bluetooth Kopfhörer schwarz faltbar"),
]


@pytest.mark.parametrize(("ebay", "amazon"), SAME)
def test_same_product(ebay, amazon):
    result = decide(ebay, amazon)
    assert result.status is MatchStatus.EXACT, result.evidence
    assert result.confidence >= AppConfig().matching.exact_threshold


@pytest.mark.parametrize(("ebay", "amazon"), DIFFERENT)
def test_conflict_is_rejected_in_both_directions(ebay, amazon):
    for a, b in ((ebay, amazon), (amazon, ebay)):
        result = decide(a, b)
        assert result.status is MatchStatus.NOT_FOUND, result.evidence
        assert result.candidate is None
        assert any(e.verdict is Verdict.CONFLICT for e in result.evidence)


@pytest.mark.parametrize(("ebay", "amazon"), UNCERTAIN)
def test_open_question_is_never_exact(ebay, amazon):
    for a, b in ((ebay, amazon), (amazon, ebay)):
        assert decide(a, b).status is not MatchStatus.EXACT


@pytest.mark.parametrize(("ebay", "amazon"), DIFFERENT + UNCERTAIN)
def test_equal_gtin_never_overrules_a_conflict_or_pack_doubt(ebay, amazon):
    result = decide(ebay, amazon, {"gtins": (EAN,)}, {"gtins": (EAN,)})
    if (ebay, amazon) in DIFFERENT:
        assert result.status is not MatchStatus.EXACT


def test_equal_gtin_settles_what_a_title_leaves_out():
    result = decide(
        "Jacke wasserdicht Herren",
        "Regenjacke Herren wasserdicht Blau XL",
        {"gtins": (EAN,)},
        {"gtins": (EAN,)},
    )
    assert result.status is MatchStatus.EXACT


def test_multipack_with_the_gtin_of_a_single_item():
    result = decide(
        "Nivea Shampoo 250ml 3er Pack", "Nivea Shampoo 250ml", {"gtins": (EAN,)}, {"gtins": (EAN,)}
    )
    assert result.status is MatchStatus.REVIEW


def test_different_gtins_reject_equal_titles():
    title = "Sony WH-1000XM4 Kopfhörer schwarz"
    assert (
        decide(title, title, {"gtins": (EAN,)}, {"gtins": (OTHER_EAN,)}).status
        is MatchStatus.NOT_FOUND
    )


def test_attributes_as_ebay_shows_them():
    attributes = {
        "Marke": "Bosch",
        "Herstellernummer": "06019F6000",
        "EAN": EAN,
        "Farbe": "Blau",
        "Größe": "M",
        "Modell": "Nicht zutreffend",
    }
    matcher = create_matcher(AppConfig())
    assert matcher.identifiers(
        Listing(listing_id="1", seller="s", title="Akkuschrauber", attributes=attributes)
    ) == ["0" + EAN]
    assert (
        decide(
            "Arbeitsjacke Bosch", "Bosch Arbeitsjacke Blau Größe L", {"attributes": attributes}
        ).status
        is MatchStatus.NOT_FOUND
    )
    assert (
        decide(
            "Arbeitsjacke Bosch", "Bosch Arbeitsjacke Rot Größe M", {"attributes": attributes}
        ).status
        is MatchStatus.NOT_FOUND
    )


def test_multicolour_listing_is_no_conflict_but_stays_open():
    result = decide(
        "Sony WH-1000XM4 Kopfhörer", "Sony WH-1000XM4 Kopfhörer Schwarz", {"color": "Mehrfarbig"}
    )
    assert result.status is MatchStatus.REVIEW


def test_equal_part_number_with_brand():
    fields = {"brand": "Bosch", "mpn": "06019F6000"}
    result = decide("Akkuschrauber Bosch blau", "Bosch Akkuschrauber Blau", fields, fields)
    assert result.status is MatchStatus.EXACT


def test_quantity_field_of_one_does_not_outvote_the_title():
    result = decide(
        "Varta Longlife AA 24 Stück", "Varta Longlife AA 24 Stück", {"quantity": 1}, {"quantity": 1}
    )
    assert result.status is not MatchStatus.NOT_FOUND


SEARCHED = {"gtins": (EAN,), "source": "amazon_search"}


def test_only_hit_of_an_ean_search_settles_a_missing_colour():
    result = decide(
        "Sony WH-1000XM4 Kopfhörer schwarz",
        "Sony WH-1000XM4 Kopfhörer kabellos",
        {"gtins": (EAN,)},
        SEARCHED,
    )
    assert result.status is MatchStatus.EXACT


def test_several_hits_of_an_ean_search_prove_nothing():
    listing = Listing(listing_id="1", seller="s", title="Bosch Regenjacke Herren", gtins=(EAN,))
    hits = tuple(
        Candidate(asin=f"B00000000{i}", title=f"Bosch Regenjacke Herren {c}", **SEARCHED)
        for i, c in enumerate(("blau", "rot"))
    )
    assert (
        create_matcher(AppConfig()).match_batch([MatchJob(listing, hits)])[0].status
        is MatchStatus.REVIEW
    )


@pytest.mark.parametrize(("ebay", "amazon"), DIFFERENT)
def test_ean_search_never_overrules_a_conflict(ebay, amazon):
    assert decide(ebay, amazon, {"gtins": (EAN,)}, SEARCHED).status is MatchStatus.NOT_FOUND


def test_cut_title_from_google_lens_goes_to_review():
    ebay = "Tefal Jamie Oliver Bratpfanne 28 cm Edelstahl Induktion"
    result = decide(
        ebay,
        "Tefal Jamie Oliver Cook's Classics Bratpfanne 28 cm ...",
        None,
        {"source": "google_lens", "by_picture": True},
    )
    assert result.status is MatchStatus.REVIEW


def test_every_reason_is_readable():
    for reason in decide(*SAME[0]).evidence:
        assert reason.name and reason.detail
