import asyncio
import collections

import numpy as np
import pytest
from matching_pictures import encoded, product

from sourcefinder.config import AppConfig, MatchingConfig
from sourcefinder.interfaces import Matcher
from sourcefinder.matching import ProductMatcher, create_matcher
from sourcefinder.models import Candidate, Listing, MatchJob, MatchStatus
from sourcefinder.providers.demo import (
    DemoCandidateProvider,
    DemoImageFetcher,
    DemoListingProvider,
    demo_case,
    demo_truth,
)


class Pictures:
    """An ImageFetcher that serves prepared pictures and counts downloads."""

    def __init__(self, **files):
        self.files, self.calls = files, collections.Counter()

    async def fetch(self, url):
        self.calls[url] += 1
        await asyncio.sleep(0)
        if self.files.get(url) == "error":
            raise OSError("no connection")
        return self.files.get(url)

    async def aclose(self): ...


TITLE = "Wandleuchte Nordlicht rund Flur Schlafzimmer"


def match(fetcher, listing, *candidates, config=None):
    matcher = ProductMatcher(config or MatchingConfig(), fetcher, embedder=lambda: None)
    prepared = asyncio.run(matcher.prepare(listing, candidates))
    return matcher.match_batch([MatchJob(listing, candidates, prepared)])[0]


def listing(**fields):
    return Listing(
        **{"listing_id": "1", "seller": "s", "title": TITLE, "image_urls": ("ours",), **fields}
    )


def candidate(asin="B000000001", **fields):
    return Candidate(**{"asin": asin, "title": TITLE, "image_urls": ("theirs",), **fields})


RED, BLUE = encoded(product(color=(200, 40, 40))), encoded(product(color=(40, 60, 200)))
RED_COPY = encoded(product(color=(200, 40, 40)), quality=60)
OTHER = encoded(product(seed=9, color=(60, 160, 60)))


def test_implements_the_interface():
    assert isinstance(create_matcher(AppConfig()), Matcher)


def test_same_picture_and_title_match():
    assert (
        match(Pictures(ours=RED, theirs=RED_COPY), listing(), candidate()).status
        is MatchStatus.EXACT
    )


@pytest.mark.parametrize(
    "theirs",
    [BLUE, OTHER, None, "error"],
    ids=["other colour", "other product", "missing", "failed"],
)
def test_title_alone_is_not_enough(theirs):
    assert (
        match(Pictures(ours=RED, theirs=theirs), listing(), candidate()).status
        is not MatchStatus.EXACT
    )


def test_same_picture_does_not_overrule_a_pack_conflict():
    result = match(
        Pictures(ours=RED, theirs=RED),
        listing(title=f"{TITLE} 10er Pack"),
        candidate(title=f"{TITLE} 20er Pack"),
    )
    assert result.status is MatchStatus.NOT_FOUND


def test_same_picture_with_a_different_title_is_not_exact():
    result = match(
        Pictures(ours=RED, theirs=RED),
        listing(),
        candidate(title="Tischlampe Sonnenhof eckig Büro"),
    )
    assert result.status is not MatchStatus.EXACT


def test_of_several_pages_for_one_product_the_first_is_taken():
    result = match(Pictures(ours=RED, theirs=RED), listing(), candidate(), candidate("B000000002"))
    assert (result.status, result.candidate.asin) == (MatchStatus.EXACT, "B000000001")
    assert len(result.alternatives) == 1


def test_two_versions_that_fit_equally_well_need_a_review():
    """The listing does not mention the diameter, but Amazon's pages show that there are two."""
    small, large = f"{TITLE} 30 cm", f"{TITLE} 50 cm"
    pictures = Pictures(ours=RED, theirs=RED)
    result = match(pictures, listing(), candidate(title=small))
    assert result.status is MatchStatus.EXACT
    result = match(
        pictures, listing(), candidate(title=small), candidate("B000000002", title=large)
    )
    assert result.status is MatchStatus.REVIEW


def test_pictures_are_downloaded_once():
    fetcher = Pictures(ours=RED, theirs=RED)
    matcher = ProductMatcher(MatchingConfig(), fetcher, embedder=lambda: None)

    async def many():
        await asyncio.gather(*(matcher.prepare(listing(), (candidate(),)) for _ in range(5)))

    asyncio.run(many())
    assert fetcher.calls == {"ours": 1, "theirs": 1}


def test_pictures_are_not_loaded_for_another_product():
    fetcher = Pictures(ours=RED, theirs=RED)
    match(fetcher, listing(title=f"{TITLE} 10er Pack"), candidate(title="Hundeleine 20er Pack"))
    assert not fetcher.calls


def test_all_products_of_a_result_page_are_compared_with_the_picture():
    """The seller's wording is far from Amazon's, and other products are worded more closely."""
    others = [
        candidate(f"B00000001{n}", title=f"{TITLE} {word}", image_urls=(f"other{n}",))
        for n, word in enumerate(["Holz", "Glas", "Metall", "Stoff", "Beton", "Draht", "Papier"])
    ]
    right = candidate("B000000099", title="Nordlicht Wandleuchte rund für den Flur, modern")
    pictures = Pictures(ours=RED, theirs=RED, **{f"other{n}": OTHER for n in range(7)})
    result = match(pictures, listing(), *others, right)
    assert (result.status, result.candidate.asin) == (MatchStatus.EXACT, "B000000099")


def test_image_matching_can_be_switched_off():
    fetcher = Pictures(ours=RED, theirs=RED)
    match(fetcher, listing(), candidate(), config=MatchingConfig(image_matching_enabled=False))
    assert not fetcher.calls


def test_wrong_ean_does_not_hide_the_right_product():
    right = candidate(
        "B000000001",
        title="Bosch Akkuschrauber GSR 12V-15 blau",
        brand="Bosch",
        gtins=("4006381333948",),
    )
    foreign = candidate(
        "B000000002", title="Vileda Wischmopp Nachfüllset", brand="Vileda", gtins=("4006381333931",)
    )
    ours = listing(
        title="Bosch Akkuschrauber GSR 12V-15 blau",
        brand="Bosch",
        gtins=("4006381333931",),
        image_urls=(),
    )
    result = match(Pictures(), ours, right, foreign)
    assert result.status is MatchStatus.REVIEW
    assert result.candidate and result.candidate.asin == "B000000001"


def test_no_candidates():
    result = match(Pictures(), listing())
    assert result.status is MatchStatus.NOT_FOUND and result.candidate is None


def test_one_broken_listing_does_not_stop_the_batch():
    matcher = ProductMatcher(MatchingConfig(), Pictures(), embedder=lambda: None)
    broken = listing(listing_id="2", attributes=5)
    results = matcher.match_batch(
        [MatchJob(listing(), (candidate(),)), MatchJob(broken, (candidate(),))]
    )
    assert [r.listing_id for r in results] == ["1", "2"]
    assert results[0].status is not MatchStatus.ERROR and results[1].status is MatchStatus.ERROR


def test_failing_image_model_is_switched_off():
    class Broken:
        def embed(self, images):
            raise RuntimeError("driver")

    matcher = ProductMatcher(MatchingConfig(), Pictures(ours=RED, theirs=OTHER), embedder=Broken)
    ours, theirs = listing(), candidate()
    prepared = asyncio.run(matcher.prepare(ours, (theirs,)))
    assert (
        matcher.match_batch([MatchJob(ours, (theirs,), prepared)])[0].status
        is not MatchStatus.ERROR
    )


def test_similar_embeddings_alone_never_approve():
    class Agrees:
        def embed(self, images):
            return np.tile(np.array([[1.0, 0.0]], np.float32), (len(images), 1))

    matcher = ProductMatcher(MatchingConfig(), Pictures(ours=RED, theirs=OTHER), embedder=Agrees)
    ours, theirs = listing(), candidate()
    prepared = asyncio.run(matcher.prepare(ours, (theirs,)))
    assert (
        matcher.match_batch([MatchJob(ours, (theirs,), prepared)])[0].status is MatchStatus.REVIEW
    )


def test_demo_catalogue_without_a_wrong_link():
    """Synthetic data: this checks the plumbing and the rules, not accuracy on real stores."""

    async def run():
        matcher = ProductMatcher(MatchingConfig(), DemoImageFetcher(), embedder=lambda: None)
        store, amazon = DemoListingProvider(), DemoCandidateProvider()
        found = collections.Counter()
        async for page, _ in store.discover(await store.resolve_seller("demo:200")):
            for item in await store.enrich(page):
                hits = await amazon.by_identifiers(matcher.identifiers(item))
                for query in (None, *matcher.queries(item)[:2]):
                    if query:
                        hits += await amazon.by_keywords(query)
                    job = MatchJob(item, tuple(hits), await matcher.prepare(item, hits))
                    result = matcher.match_batch([job])[0]
                    if result.status is MatchStatus.EXACT:
                        break
                truth = demo_truth(item.listing_id)
                if result.status is MatchStatus.EXACT:
                    assert result.candidate and result.candidate.asin == truth, item.title
                found[demo_case(item.listing_id).name, result.status] += 1
        return found

    found = asyncio.run(run())
    assert found["identifier", MatchStatus.EXACT] >= 54  # of 60; the demo cuts off some titles
    assert found["pack_conflict", MatchStatus.EXACT] == 0
    assert found["size_conflict", MatchStatus.EXACT] == 0
    assert found["model_conflict", MatchStatus.EXACT] == 0


OTHER_WORDS = "Kleine Lampe für die Diele, moderner Stil"


def test_same_picture_from_an_image_search_goes_to_review_whatever_the_title_says():
    pictures = Pictures(ours=encoded(product(1)), theirs=encoded(product(1, size=600)))
    hit = Candidate("B000000001", OTHER_WORDS, ("theirs",), by_picture=True)
    # Many better worded, but wrong products from the text search must not push it aside.
    noise = [Candidate(f"B00000001{i}", f"Wandleuchte Bad eckig Glas Modell{i}x") for i in range(8)]
    result = match(pictures, listing(), *noise, hit)
    assert (result.status, result.candidate.asin) == (MatchStatus.REVIEW, "B000000001")
    unseen = Candidate("B000000001", OTHER_WORDS, ("theirs",))
    assert match(pictures, listing(), unseen).status is MatchStatus.NOT_FOUND


@pytest.mark.parametrize(
    ("title", "theirs", "status"),
    [
        (OTHER_WORDS, product(2, (30, 30, 160)), MatchStatus.NOT_FOUND),  # only looks alike
        ("Wandleuchte Nordlicht rund", None, MatchStatus.REVIEW),  # nothing to compare
        ("Wandleuchte Nordlicht rund 2er Pack", product(1), MatchStatus.REVIEW),
    ],
)
def test_an_image_search_alone_never_makes_an_exact_match(title, theirs, status):
    files = {"ours": encoded(product(1))}
    if theirs is not None:
        files["theirs"] = encoded(theirs)
    hit = Candidate("B000000001", title, ("theirs",), by_picture=True)
    assert match(Pictures(**files), listing(), hit).status is status


def test_a_conflict_still_rejects_what_the_image_search_found():
    pictures = Pictures(ours=encoded(product(1)), theirs=encoded(product(1)))
    hit = Candidate("B000000001", f"{TITLE} 60 cm", ("theirs",), by_picture=True)
    result = match(pictures, listing(title=f"{TITLE} 30 cm"), hit)
    assert result.status is MatchStatus.NOT_FOUND
