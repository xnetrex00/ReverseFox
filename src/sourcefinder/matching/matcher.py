# ruff: noqa: E501
"""The matching engine: cheap comparisons first, pictures only where they can change the decision."""

from __future__ import annotations

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from threading import Lock

from ..config import AppConfig, MatchingConfig
from ..interfaces import ImageFetcher
from ..models import Candidate, Evidence, Listing, MatchJob, MatchResult, MatchStatus, Verdict
from . import score
from .compare import Level, compare
from .embedding import Embedder, create_embedder
from .facts import Product, describe
from .images import HttpImageFetcher, Likeness, Picture, judge, load_picture
from .ocr import create_reader
from .queries import build_queries
from .score import Assessment

log = logging.getLogger(__name__)

_CACHED_PICTURES = 600  # about 0.6 MB each at most
_COMPARED_CANDIDATES = 4  # pictures are compared only with the best few
_SAME_FROM_CLIP = 0.90
_DIFFERENT_BELOW_CLIP = 0.45
_WAY_RANK = {"gtin": 3, "search": 2, "mpn": 2, "model": 1, "image": 1, "title": 1}

Prepared = Mapping[str, Picture | None]


class ProductMatcher:
    """Implements ``interfaces.Matcher``."""

    version = "3"

    def __init__(
        self,
        config: MatchingConfig,
        fetcher: ImageFetcher | None = None,
        *,
        download_concurrency: int = 16,
        embedder: Callable[[], Embedder | None] | None = None,
    ) -> None:
        self._config = config
        self._fetcher = fetcher
        self._own_fetcher = fetcher is None
        self._download_concurrency = download_concurrency
        self._make_embedder = embedder or (
            lambda: create_embedder(config.device, config.image_batch_size)
        )
        self._embedder: Embedder | None = None
        self._embedder_ready = False
        self._read_text = create_reader() if config.ocr_enabled else None
        self._pictures: OrderedDict[str, Picture | None] = OrderedDict()
        self._loading: dict[str, asyncio.Task[Picture | None]] = {}
        self._lock = Lock()
        self._deciding = Lock()

    # ------------------------------------------------------------------- cheap steps

    def identifiers(self, listing: Listing) -> list[str]:
        return sorted(describe(listing).gtins)

    def queries(self, listing: Listing) -> list[str]:
        return build_queries(listing)

    def _assess_all(self, listing: Product, candidates: Sequence[Candidate]) -> list[Assessment]:
        unique: dict[str, Candidate] = {}
        for c in candidates:  # best first, which decides between equally good ones
            unique.setdefault(c.asin, c)
        products = {asin: describe(c) for asin, c in unique.items()}
        hits = {
            asin for asin, p in products.items() if p.gtins_from_search and p.gtins & listing.gtins
        }
        found = [
            score.assess(listing, c, products[asin], only_hit=hits == {asin})
            for asin, c in unique.items()
        ]
        if any(a.misused_gtin for a in found):
            # The listing's EAN is wrong, so it must not rule out the right product. A person has to confirm it.
            without = replace(listing, gtins=frozenset())
            found = [
                a
                if a.misused_gtin
                else score.assess(without, a.candidate, a.product, wrong_gtin=True)
                for a in found
            ]
        return sorted(found, key=_rank, reverse=True)

    def _needing_pictures(self, assessments: Sequence[Assessment]) -> list[Assessment]:
        if not self._config.image_matching_enabled:
            return []
        open_ones = [a for a in assessments if not a.rejected and _plausible(a)]
        if any(a.way == "gtin" and a.confidence >= self._config.exact_threshold for a in open_ones):
            return []
        # What an image search found may share few words with the listing and still be the product.
        found = [a for a in open_ones if a.candidate.by_picture][:_COMPARED_CANDIDATES]
        others = [a for a in open_ones if not a.candidate.by_picture][:_COMPARED_CANDIDATES]
        return found + others

    # ------------------------------------------------------------------- pictures

    async def prepare(self, listing: Listing, candidates: Sequence[Candidate]) -> Prepared:
        """Download the pictures that can still change the decision for this listing."""
        chosen = self._needing_pictures(self._assess_all(describe(listing), candidates))
        ours = listing.image_urls[: self._config.max_images_per_product]
        if not chosen or not ours:
            return {}
        urls = list(ours)
        for a in chosen:
            urls += a.candidate.image_urls[: self._config.max_images_per_product]
        urls = list(dict.fromkeys(urls))
        pictures = await asyncio.gather(*(self._picture(u) for u in urls))
        return dict(zip(urls, pictures, strict=True))

    async def _picture(self, url: str) -> Picture | None:
        with self._lock:
            if url in self._pictures:
                self._pictures.move_to_end(url)
                return self._pictures[url]
        task = self._loading.get(url)
        if task is None:
            task = asyncio.create_task(self._load(url))
            self._loading[url] = task
            task.add_done_callback(lambda _: self._loading.pop(url, None))
        return await asyncio.shield(task)

    async def _load(self, url: str) -> Picture | None:
        if self._fetcher is None:
            self._fetcher = HttpImageFetcher(self._download_concurrency)
        try:
            data = await self._fetcher.fetch(url)
            picture = await asyncio.to_thread(load_picture, data)
        except Exception as error:  # one bad picture must not stop a scan
            log.info("Picture skipped: %s", type(error).__name__)
            return None
        if picture is not None:  # a failed download may work the next time
            with self._lock:
                self._pictures[url] = picture
                while len(self._pictures) > _CACHED_PICTURES:
                    self._pictures.popitem(last=False)
        return picture

    def _embed(self, pictures: list[Picture]) -> None:
        waiting = list(
            {id(p): p for p in pictures if p.embedding is None and p.informative}.values()
        )
        if not waiting:
            return
        if not self._embedder_ready:
            self._embedder = self._make_embedder()
            self._embedder_ready = True
        if self._embedder is None:
            return
        try:
            for picture, vector in zip(
                waiting, self._embedder.embed([p.clip_input for p in waiting]), strict=True
            ):
                picture.embedding = vector
        except Exception as error:
            log.warning("Image model switched off after an error: %s", error)
            self._embedder = None

    # ------------------------------------------------------------------- decision

    def match_batch(self, jobs: Sequence[MatchJob]) -> list[MatchResult]:
        with self._deciding:  # a scan and the check of stored results share the matcher
            return self._match_batch(jobs)

    def _match_batch(self, jobs: Sequence[MatchJob]) -> list[MatchResult]:
        work: list[tuple[MatchJob, Product, list[Assessment]] | MatchResult] = []
        for job in jobs:
            try:
                product = describe(job.listing)
                work.append((job, product, self._assess_all(product, job.candidates)))
            except Exception as error:
                work.append(_error(job, error))

        to_embed: list[Picture] = []
        pending: list[tuple[MatchJob, Assessment, list[Picture | None], list[Picture | None]]] = []
        for entry in work:
            if isinstance(entry, MatchResult):
                continue
            job, _, assessments = entry
            pictures: Prepared = job.prepared or {}
            limit = self._config.max_images_per_product
            for a in self._needing_pictures(assessments):
                ours = [pictures.get(u) for u in job.listing.image_urls[:limit]]
                theirs = [pictures.get(u) for u in a.candidate.image_urls[:limit]]
                a.images_missing = not any(ours) or not any(theirs)
                if a.images_missing:
                    continue
                pending.append((job, a, ours, theirs))
                # Embeddings only refine undecided pairs, so skip them when the text already decides.
                if a.way is None or a.confidence < self._config.exact_threshold:
                    to_embed += [p for p in (*ours, *theirs) if p]
        self._embed(to_embed)

        for _, a, ours, theirs in pending:
            try:
                a.image = judge(
                    ours,
                    theirs,
                    similar_from=_SAME_FROM_CLIP,
                    different_below=_DIFFERENT_BELOW_CLIP,
                )
                if (
                    self._read_text
                    and a.image
                    and a.image.likeness in (Likeness.SAME, Likeness.EDITED)
                    and ours[0]
                    and theirs[0]
                ):
                    a.checks += self._read_text.compare(ours[0], theirs[0])
                score.decide(a)
            except Exception as error:
                log.info("Picture comparison skipped: %s", error)
                a.images_missing = True

        results = []
        for entry in work:
            if isinstance(entry, MatchResult):
                results.append(entry)
                continue
            job, product, assessments = entry
            try:
                results.append(self._result(job, sorted(assessments, key=_rank, reverse=True)))
            except Exception as error:
                results.append(_error(job, error))
        return results

    def _result(self, job: MatchJob, ranked: list[Assessment]) -> MatchResult:
        listing_id = job.listing.listing_id
        if not ranked:
            note = Evidence(
                "Search", None, Verdict.NEUTRAL, "No Amazon product was found for this listing"
            )
            return MatchResult(listing_id, MatchStatus.NOT_FOUND, 0.0, None, (note,))
        config = self._config
        best, others = ranked[0], ranked[1:]
        alternatives = tuple(
            a.candidate
            for a in others
            if not a.rejected and a.confidence >= config.review_threshold / 2
        )[:5]
        reasons = score.evidence(best, images_enabled=config.image_matching_enabled)

        if best.way and best.confidence >= config.exact_threshold:
            if rival := _rival(best, others, config.exact_threshold):
                note = Evidence(
                    "Ambiguity",
                    None,
                    Verdict.NEUTRAL,
                    f"{rival.candidate.asin} fits just as well, so the exact variant is not certain",
                )
                return MatchResult(
                    listing_id,
                    MatchStatus.REVIEW,
                    89.0,
                    best.candidate,
                    (note, *reasons),
                    alternatives,
                )
            return MatchResult(
                listing_id,
                MatchStatus.EXACT,
                best.confidence,
                best.candidate,
                reasons,
                alternatives,
            )
        if not best.rejected and best.confidence >= config.review_threshold:
            return MatchResult(
                listing_id,
                MatchStatus.REVIEW,
                best.confidence,
                best.candidate,
                reasons,
                alternatives,
            )
        return MatchResult(
            listing_id, MatchStatus.NOT_FOUND, best.confidence, None, (_closest(best), *reasons)
        )

    def close(self) -> None:
        """Release models and pictures. The engine closes a fetcher that it passed in."""
        with self._deciding, self._lock:
            self._pictures.clear()
            self._embedder = None
            self._embedder_ready = False

    async def aclose(self) -> None:
        if self._own_fetcher and self._fetcher is not None:
            await self._fetcher.aclose()
            self._fetcher = None


def _rank(a: Assessment) -> tuple[bool, int, float, float]:
    return (not a.rejected, _WAY_RANK.get(a.way or "", 0), a.confidence, a.title_score)


def _plausible(a: Assessment) -> bool:
    """Worth the cost of comparing pictures."""
    if a.candidate.by_picture or not a.product.words:
        return True
    if a.kinds & {"gtin", "gtin_search", "mpn", "model"}:
        return True
    return a.title_score >= 0.3


def _rival(best: Assessment, others: Sequence[Assessment], threshold: float) -> Assessment | None:
    """Another version of the product that qualifies as well.

    Amazon often has several pages for one product. If nothing tells them apart, the best one will do.
    """
    for other in others:
        if other.way is None or other.confidence < threshold:
            continue
        if best.way == "gtin" or _WAY_RANK[best.way or "image"] > _WAY_RANK[other.way]:
            continue
        if _are_versions(best, other):
            return other
    return None


#: Open between two Amazon pages, these do not make them different versions.
_SAME_VERSION = {"brand", "model_differs", "model_partial", "material", "part", "versions"}


def _are_versions(a: Assessment, b: Assessment) -> bool:
    ignored = set(_SAME_VERSION)
    if a.image and b.image and a.image.main and b.image.main:
        ignored.add("color")
    return any(
        c.level is Level.HARD
        or (c.level is Level.BLOCK and not c.minor and c.kind not in ignored)
        for c in compare(a.product, b.product)
    )


def _closest(a: Assessment) -> Evidence:
    conflict = next((c for c in a.checks if c.level is Level.HARD), None)
    if conflict:
        detail = f"{a.candidate.asin} was rejected. {conflict.name}: {conflict.detail}"
    else:
        detail = f"{a.candidate.asin} has too little in common with the listing"
    return Evidence("Closest candidate", None, Verdict.NEUTRAL, detail)


def _error(job: MatchJob, error: Exception) -> MatchResult:
    log.exception("Matching failed for listing %s", job.listing.listing_id)
    return MatchResult(
        job.listing.listing_id, MatchStatus.ERROR, error=f"Matching failed: {type(error).__name__}"
    )


def create_matcher(config: AppConfig, fetcher: ImageFetcher | None = None) -> ProductMatcher:
    return ProductMatcher(
        config.matching, fetcher, download_concurrency=config.engine.network_concurrency
    )
