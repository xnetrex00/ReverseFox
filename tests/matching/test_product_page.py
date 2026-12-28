"""The matcher asks for a product's own page, and picks the right version from it.

The page is invented, in the form in which Amazon writes its scripts.
"""

import json
from dataclasses import replace

import pytest
from test_matcher import BLUE, OTHER, RED, Pictures, match

from sourcefinder.models import ONE_VERSION, VERSIONS, Candidate, Listing, MatchStatus
from sourcefinder.providers.amazon import read_product_page

OURS = "https://i.ebayimg.com/images/g/a/s-l1600.jpg"
MAIN = "https://m.media-amazon.com/images/I/71main.jpg"
SHOWN = "B000000001"


def page(title, labels, versions, *, pictures=None, details=""):
    """``versions``: the values of each ASIN. The first one is the page's product."""
    names = [f"dimension_{n}" for n in range(len(labels))]
    colours = json.dumps({"colorImages": pictures or {}}, ensure_ascii=False).replace("'", "\\'")
    return f"""<html><body><span id="productTitle"> {title} </span>
    <img id="landingImage" data-old-hires="{MAIN}">
    <table id="productDetails_techSpec_section_1">{details}</table>
    <script>var dataToReturn = {{
      "currentAsin" : "{next(iter(versions))}",
      "parentAsin" : "B0PARENT01",
      "dimensionsDisplay" : {json.dumps(labels, ensure_ascii=False)},
      "dimensions" : {json.dumps(names)},
      "dimensionValuesDisplayData" : {json.dumps(versions, ensure_ascii=False)},
      "prioritizeReqPrefetch" : 1
    }};</script>
    <script>var obj = jQuery.parseJSON('{colours}');</script></body></html>"""


def read(*args, **options):
    return read_product_page(page(*args, **options), SHOWN, "amazon_page")


def judge(title, candidates, *, theirs=RED, **fields):
    listing = Listing("1", "s", title, image_urls=(OURS,), **fields)
    small = MAIN.replace(".jpg", "._SL640_.jpg")
    tiny = MAIN.replace(".jpg", "._SL160_.jpg")
    fetcher = Pictures(**{MAIN: theirs, small: theirs, tiny: theirs})
    real = fetcher.fetch

    async def fetch(url):
        return RED if "ebayimg" in url else await real(url)

    fetcher.fetch = fetch
    return match(fetcher, listing, *candidates)


def on_result_page(title):
    return [Candidate(SHOWN, title, (MAIN,), source="amazon_search")]


HOOKS = "Vorhangringe Metall mit Klammern"
PACKS = {"B000000001": ["10 Stück"], "B000000002": ["20 Stück"], "B000000003": ["50 Stück"]}
SANDAL = "Riemchensandale Sommer Damen flach"
SIZES = {
    "B000000001": ["Beige", "38"],
    "B000000002": ["Beige", "39"],
    "B000000003": ["Schwarz", "39"],
    "B000000004": ["Schwarz", "38"],
}


def test_versions_of_a_page():
    first, second, *rest = read(f"{SANDAL}, Beige, 38", ["Farbe", "Größe"], SIZES)
    assert (first.asin, first.color, first.size) == (SHOWN, "Beige", "38")
    assert (second.asin, second.color, second.size) == ("B000000002", "Beige", "39")
    assert first.title == f"{SANDAL}, Beige, Größe 38"
    assert second.title == f"{SANDAL}, Beige, Größe 39"
    assert first.image_urls == second.image_urls == (MAIN,)
    assert [c.image_urls for c in rest] == [(), ()]
    assert {c.parent_asin for c in (first, second, *rest)} == {"B0PARENT01"}
    assert first.attributes[VERSIONS] == "Farbe, Größe"


def test_pictures_of_the_other_colours():
    pictures = {
        "Beige": [{"large": "https://m.media-amazon.com/images/I/71main._AC_.jpg"}],
        "Schwarz": [{"hiRes": None, "large": "https://m.media-amazon.com/images/I/71b._AC_.jpg"}],
    }
    found = read(SANDAL, ["Farbe", "Größe"], SIZES, pictures=pictures)
    assert found[2].image_urls == ("https://m.media-amazon.com/images/I/71b.jpg",)


@pytest.mark.parametrize("html", ["<p>Neu</p>", page("", ["Farbe"], {SHOWN: ["Rot"]})])
def test_unreadable_page(html):
    assert read_product_page(html, SHOWN, "x") == []


def test_page_without_versions_or_with_unreadable_ones():
    whole = page(HOOKS, ["Größe"], PACKS)
    for html in (
        whole.replace("dimensionValuesDisplayData", "x"),
        whole.replace("dimensionsDisplay", "x"),
        whole.replace('"B000000001": ["10', '"B000000009": ["10'),
        whole.replace('{"B000000001": [', '{"B000000001": '),
    ):
        (only,) = read_product_page(html, SHOWN, "x")
        assert (only.asin, only.title) == (SHOWN, HOOKS)


@pytest.mark.parametrize(
    ("title", "own", "other", "expected"),
    [
        ("Ringe Metall 10er Pack", "10 Stück", "20 Stück", "Ringe Metall Pack, 20 Stück"),
        ("Kabel 2m lang", "2 m", "3 m", "Kabel lang, 3 m"),
        ("Shirt Herren M", "M", "L", "Shirt Herren, Größe L"),
        ("Jacke schwarzes Leder (Schwarz matt)", "Schwarz matt", "Rot", "Jacke Leder, Rot"),
        ("Box 1,5 l blau", "1,5 l", "15 l", "Box blau, 15 l"),
        ("Akku GSR 12V-15 2er Set", "2er Set", "4er Set", "Akku GSR 12V-15, 4er Set"),
    ],
)
def test_title_of_another_version(title, own, other, expected):
    found = read(title, ["Größe"], {SHOWN: [own], "B000000002": [other]})
    assert found[1].title == expected


@pytest.mark.parametrize(
    ("ebay", "asin"),
    [
        (f"10x {HOOKS}", "B000000001"),
        (f"{HOOKS} 20 Stück", "B000000002"),
        (f"{HOOKS} 50er Pack", "B000000003"),
    ],
)
@pytest.mark.parametrize("shown", [HOOKS, f"{HOOKS} 10 Stück", f"{HOOKS} 10er Pack"])
def test_the_right_pack_count_is_found_on_the_page(ebay, asin, shown):
    versions = read(shown, ["Größe"], PACKS)
    result = judge(ebay, versions)
    assert (result.status, result.candidate.asin) == (MatchStatus.EXACT, asin), result.evidence


@pytest.mark.parametrize("ebay", [HOOKS, f"{HOOKS} 30 Stück", f"{HOOKS} 100er Pack"])
def test_no_link_if_the_pack_count_is_not_there_or_not_known(ebay):
    result = judge(ebay, read(f"{HOOKS} 10er Pack", ["Größe"], PACKS))
    assert result.status is not MatchStatus.EXACT, result.evidence


@pytest.mark.parametrize(
    ("ebay", "fields", "asin"),
    [
        (f"{SANDAL} Beige 39", {}, "B000000002"),
        (f"{SANDAL} Beige Gr. 39", {}, "B000000002"),
        (SANDAL, {"color": "Beige", "size": "39"}, "B000000002"),
        (SANDAL, {"attributes": {"Farbe": "Beige", "EU-Schuhgröße": "38"}}, "B000000001"),
    ],
)
def test_the_right_size_is_found_on_the_page(ebay, fields, asin):
    versions = read(f"{SANDAL}, Beige, 38", ["Farbe", "Größe"], SIZES)
    result = judge(ebay, versions, **fields)
    assert (result.status, result.candidate.asin) == (MatchStatus.EXACT, asin), result.evidence


def test_colour_of_the_same_product_that_amazon_showed_in_another_one():
    versions = read(f"{SANDAL}, Beige, 38", ["Farbe", "Größe"], SIZES)
    result = judge(f"{SANDAL} Schwarz 39", versions, theirs=BLUE)
    assert (result.status, result.candidate.asin) == (MatchStatus.EXACT, "B000000003")
    # Another product in the picture says nothing about any of them.
    result = judge(f"{SANDAL} Schwarz 39", versions, theirs=OTHER)
    assert result.status is not MatchStatus.EXACT


def test_the_same_picture_but_the_listing_names_another_colour():
    versions = read(f"{SANDAL}, Beige, 38", ["Farbe", "Größe"], SIZES)
    result = judge(f"{SANDAL} Rot 39", versions)
    assert result.status is not MatchStatus.EXACT, result.evidence


@pytest.mark.parametrize(
    ("ebay", "amazon", "theirs", "asked"),
    [
        (f"{HOOKS} 20 Stück", f"{HOOKS} 10 Stück", RED, True),
        (f"{HOOKS} 20 Stück", HOOKS, RED, True),
        (f"{HOOKS} Schwarz", f"{HOOKS} Weiß", BLUE, True),
        # The listing has to answer these, or nothing is open.
        (HOOKS, f"{HOOKS} 20 Stück", RED, False),
        (HOOKS, HOOKS, RED, False),
        # Another product.
        (f"{HOOKS} 20 Stück", f"{HOOKS} 10 Stück", OTHER, False),
        (f"{HOOKS} 20 Stück", "Duschvorhang Textil 10 Stück", RED, False),
    ],
)
def test_when_the_page_is_worth_a_look(ebay, amazon, theirs, asked):
    result = judge(ebay, on_result_page(amazon), theirs=theirs)
    assert result.look_at == (SHOWN if asked else None), result.evidence


def test_result_page_says_that_there_are_several_sizes():
    shown = Candidate(SHOWN, HOOKS, (MAIN,), attributes={VERSIONS: "Größe"}, source="amazon_search")
    # Which one would it be? The listing's own page may tell, Amazon's does not.
    result = judge(HOOKS, [shown])
    assert (result.status, result.look_at) == (MatchStatus.REVIEW, None)
    assert judge(f"{HOOKS} Größe M", [shown]).look_at == SHOWN


def test_plain_first_word_of_a_title_is_no_brand():
    """Without a picture, two titles are enough only if the brand is in both."""
    title = "Riemchensandale Sommer Damen flach Beige Größe 39"
    for ebay, status in ((title, MatchStatus.REVIEW), (f"Birkenstock {title}", MatchStatus.EXACT)):
        found = [Candidate(SHOWN, ebay, source="amazon_search")]
        assert judge(ebay, found).status is status


def test_unbranded_goods_under_the_code_and_label_of_a_reseller():
    codes = {"gtins": ("4006381333931",), "brand": "Hausfreund24"}
    page_of = {"gtins": ("4001686301265",), "brand": "Wohnglück"}
    found = Candidate(SHOWN, HOOKS, (MAIN,), source="amazon_page", **page_of)
    assert judge(HOOKS, [found], **codes).status is MatchStatus.EXACT
    assert judge(HOOKS, [found], theirs=OTHER, **codes).status is not MatchStatus.EXACT
    # The code of a known brand is its own.
    branded = {**codes, "brand": "Bosch"}
    assert judge(f"Bosch {HOOKS}", [found], **branded).status is not MatchStatus.EXACT


def test_a_page_is_not_asked_for_twice():
    result = judge(f"{HOOKS} 30 Stück", read(f"{HOOKS} 10er Pack", ["Größe"], PACKS))
    assert result.status is not MatchStatus.EXACT
    assert result.look_at is None


def gallery(*urls, choice='<div id="twister_feature_div" class="celwidget"> </div>'):
    shown = json.dumps([{"hiRes": None, "large": url} for url in urls])
    return f"""<html><body><span id="productTitle">{HOOKS}</span>
    <img id="landingImage" data-old-hires="{MAIN}">{choice}
    <script>var data = {{ 'colorImages': {{ 'initial': {shown} }}, 'other': 1 }};</script>"""


SECOND = "https://m.media-amazon.com/images/I/72second.jpg"


def test_all_pictures_of_the_page_are_read():
    video = "https://m.media-amazon.com/images/I/73PKmb-play-button-overlay.jpg"
    shown = [MAIN.replace(".jpg", "._AC_SL1500_.jpg"), SECOND, video, "http://example.com/x.jpg"]
    (found,) = read_product_page(gallery(*shown), SHOWN, "amazon_page")
    assert found.image_urls == (MAIN, SECOND)
    many = [SECOND.replace("72", str(n)) for n in range(10, 40)]
    (found,) = read_product_page(gallery(*many), SHOWN, "amazon_page")
    assert (found.image_urls[0], len(found.image_urls)) == (MAIN, 8)


@pytest.mark.parametrize("broken", ["'initial': [", "'initial': 7, 'x': [", "'first': ["])
def test_unreadable_pictures(broken):
    html = gallery(SECOND).replace("'initial': [", broken).replace(SECOND + '"}]', SECOND)
    (found,) = read_product_page(html, SHOWN, "amazon_page")
    assert found.image_urls == (MAIN,)


@pytest.mark.parametrize(
    ("choice", "known"),
    [
        ('<div id="twister_feature_div" class="celwidget">\n </div>', True),
        ('<div id="twister_feature_div"><form id="twister"></form></div>', False),
        ('<div id="twister_feature_div"></div><div id="variation_size_name"></div>', False),
        ("", False),
    ],
)
def test_page_of_a_product_without_other_versions(choice, known):
    (found,) = read_product_page(gallery(SECOND, choice=choice), SHOWN, "amazon_page")
    assert found.attributes.get(VERSIONS) == (ONE_VERSION if known else None)


def test_the_seller_took_the_second_picture():
    (found,) = read_product_page(gallery(MAIN, SECOND), SHOWN, "amazon_page")
    pictures = Pictures(**{MAIN: OTHER, SECOND: RED, "ours": RED})
    listing = Listing("1", "s", HOOKS, image_urls=("ours",))
    result = match(pictures, listing, found)
    assert result.status is MatchStatus.EXACT, result.evidence
    sized = replace(found, title=f"{HOOKS}, 20 Stück")
    assert match(pictures, listing, sized).ask_listing  # the listing's page may say how many
    # The result page has only the main one, so the product's page is worth a look.
    shown = replace(found, image_urls=(MAIN,), attributes={}, source="amazon_search")
    result = match(pictures, listing, shown)
    assert result.status is not MatchStatus.EXACT


def colours(*names):
    """The products of a result page that share one photo, each read from its own page."""
    return [
        Candidate(
            f"B{n:09d}",
            f"{HOOKS}, {name}",
            (MAIN,),
            attributes={VERSIONS: ONE_VERSION},
            source="amazon_page",
        )
        for n, name in enumerate(names)
    ]


def test_a_colour_that_only_amazon_names_is_settled_if_there_is_no_other():
    assert judge(HOOKS, colours("Schwarz")).status is MatchStatus.EXACT
    # The same photo for two colours: the picture does not tell which one is for sale.
    assert judge(HOOKS, colours("Schwarz", "Weiß")).status is not MatchStatus.EXACT


@pytest.mark.parametrize("detail", ["20 Stück", "Größe 39"])
def test_size_and_count_stay_open_even_if_there_is_no_other_version(detail):
    result = judge(HOOKS, colours(detail))
    assert result.status is not MatchStatus.EXACT, result.evidence
    assert result.ask_listing
