import asyncio
import io
import time
from collections import Counter

import imagehash
import pytest
from PIL import Image

from sourcefinder.identifiers import normalize_asin, normalize_gtin
from sourcefinder.interfaces import CandidateProvider, ImageFetcher, ListingProvider, SellerNotFound
from sourcefinder.models import PartitionStatus
from sourcefinder.providers.demo import (
    CASES,
    DemoCandidateProvider,
    DemoImageFetcher,
    DemoListingProvider,
    _product,
    _product_from_series,
    demo_case,
    demo_truth,
)


async def collect(provider, seller, resume=()):
    listings, parts = {}, {}
    async for page, part in provider.discover(seller, resume):
        listings.update((item.listing_id, item) for item in page)
        parts[part.key] = part
    return listings, parts


def test_implements_the_interfaces():
    assert isinstance(DemoListingProvider(), ListingProvider)
    assert isinstance(DemoCandidateProvider(), CandidateProvider)
    assert isinstance(DemoImageFetcher(), ImageFetcher)


async def test_store_size_and_input_forms():
    provider = DemoListingProvider()
    listings, _ = await collect(provider, await provider.resolve_seller("demo:5000"))
    assert len(listings) == 5000
    url = "https://www.ebay.de/str/mein-shop?_tab=1"
    assert await provider.resolve_seller(url) == "demo:240:mein-shop"
    with pytest.raises(SellerNotFound):
        await provider.resolve_seller("demo:0")


async def test_large_store_is_partitioned_and_resumes_where_it_stopped():
    provider = DemoListingProvider()
    everything, parts = await collect(provider, "demo:25000")
    assert len(everything) == 25000
    assert parts["all"].status is PartitionStatus.SPLIT
    assert [p.expected for p in parts.values()] == [25000, 10000, 10000, 5000]

    seen, stored = {}, {}
    async for page, part in provider.discover("demo:25000"):
        seen.update((item.listing_id, item) for item in page)
        stored[part.key] = part
        if len(seen) >= 12_000:
            break
    rest, _ = await collect(provider, "demo:25000", list(stored.values()))
    assert len(rest) < 14_000
    assert seen | rest == everything


async def test_search_results_have_the_gaps_of_real_ones():
    provider, amazon = DemoListingProvider(), DemoCandidateProvider()
    listings, _ = await collect(provider, "demo:40")
    for item in listings.values():
        assert not item.gtins and not item.attributes and not item.enriched
        found = await amazon.by_keywords(item.title)
        assert found and all(c.title and c.image_urls and not c.gtins for c in found)
        seen = await amazon.by_image(item.image_urls[0])
        assert not any(c.image_urls for c in seen)
        truth = demo_truth(item.listing_id)
        assert truth is None or truth in [c.asin for c in seen]


async def test_demo_data_is_valid_and_deterministic():
    listings, _ = await collect(DemoListingProvider(), "demo:400")
    again, _ = await collect(DemoListingProvider(), "demo:400")
    assert listings == again
    amazon = DemoCandidateProvider()
    enriched = await DemoListingProvider().enrich(list(listings.values()))
    for item in enriched:
        assert item.enriched and item.quantity != 0 and len(item.title) <= 80
        truth = demo_truth(item.listing_id)
        assert truth is None or normalize_asin(truth) == truth
        case = demo_case(item.listing_id)
        if case.gtin in ("own", "foreign"):
            code = normalize_gtin(item.gtins[0])
            found = await amazon.by_identifiers([code])
            asins = [c.asin for c in found]
            assert all(code in [normalize_gtin(g) for g in c.gtins] for c in found)
            if case.gtin == "own":
                assert asins == ([truth] if truth else [])
            else:
                assert asins and truth not in asins


async def test_keyword_search_finds_the_product_but_never_a_wrong_variant_only_product():
    listings, _ = await collect(DemoListingProvider(), "demo:400")
    amazon = DemoCandidateProvider()
    for item in listings.values():
        found = {c.asin: c for c in await amazon.by_keywords(item.title)}
        truth = demo_truth(item.listing_id)
        assert len(found) > 1
        if truth:
            assert truth in found
        if demo_case(item.listing_id).name == "pack_conflict":
            (own,) = await DemoListingProvider().enrich([item])
            same = [c.title for c in found.values() if own.model in c.title]
            assert same and not any(f", {own.quantity} Stück" in title for title in same)


async def test_stores_share_products():
    a, _ = await collect(DemoListingProvider(), "demo:240:alpha")
    b, _ = await collect(DemoListingProvider(), "demo:240:beta")
    assert not a.keys() & b.keys()
    assert {demo_truth(i) for i in a} & {demo_truth(i) for i in b} - {None}


def test_block_contents():
    truths = [demo_truth(f"demo-0000-{n}") for n in range(20)]
    assert sum(t is not None for t in truths) == 15
    assert Counter(c.name for c in CASES)["duplicate"] == 1
    assert len({t for t in truths if t}) == 14
    names = [_product(n).series for n in range(20_000)]
    assert len(set(names)) == len(names)
    assert all(_product_from_series(name) == n for n, name in enumerate(names))


async def test_pictures():
    fetcher = DemoImageFetcher()
    assert await fetcher.fetch("https://example.com/a.jpg") is None

    async def phash(url):
        return imagehash.phash(Image.open(io.BytesIO(await fetcher.fetch(url))))

    distances = {"resized": [], "background": [], "other": []}
    for n in range(40):
        base = await phash(f"demo://amazon/{n}/0/0.jpg")
        for style in ("resized", "background"):
            distances[style].append(base - await phash(f"demo://ebay/{n}/0/{style}/0.jpg"))
        distances["other"].append(base - await phash(f"demo://amazon/{n + 40}/0/0.jpg"))
    same = await fetcher.fetch("demo://ebay/3/0/same/0.jpg")
    assert same == await fetcher.fetch("demo://amazon/3/0/0.jpg")
    assert max(distances["resized"]) <= 6
    assert sorted(distances["other"])[4] > 12


@pytest.mark.load
def test_100k_listings():
    async def run():
        return await collect(DemoListingProvider(), "demo:100000")

    start = time.perf_counter()
    listings, _ = asyncio.run(run())
    print(f"100,000 demo listings in {time.perf_counter() - start:.1f} s")
    assert len(listings) == 100_000
