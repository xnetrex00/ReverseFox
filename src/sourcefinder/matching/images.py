# ruff: noqa: E501
"""Safe loading of untrusted product images, and comparison without a neural network."""

from __future__ import annotations

import asyncio
import hashlib
import io
import ipaddress
import logging
import math
import re
import socket
import warnings
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import IntEnum
from threading import Lock
from typing import Any
from urllib.parse import urljoin, urlsplit

import cv2
import httpx
import numpy as np
from PIL import Image, ImageOps

log = logging.getLogger(__name__)

MAX_BYTES = 10 * 1024 * 1024
MAX_PIXELS = 50_000_000
_FORMATS = ("JPEG", "PNG", "WEBP", "GIF")
_WORK_SIZE = 512
CLIP_SIZE = 224


# --------------------------------------------------------------------------- download


class HttpImageFetcher:
    """Downloads images over https. Refuses private addresses, large files and anything not an image."""

    def __init__(
        self,
        concurrency: int = 16,
        timeout: float = 15.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            limits=httpx.Limits(max_connections=concurrency),
            headers={"Accept": "image/jpeg,image/png,image/webp,image/*;q=0.5"},
            transport=transport,
        )
        self._slots = asyncio.Semaphore(concurrency)

    async def fetch(self, url: str) -> bytes | None:
        smaller = _smaller(url)
        if smaller != url and (data := await self._get(smaller)) is not None:
            return data
        return await self._get(url)

    async def _get(self, url: str) -> bytes | None:
        async with self._slots:
            try:
                for _ in range(4):
                    if not await _is_public_https(url):
                        log.info("Image address refused: %s", _host(url))
                        return None
                    async with self._client.stream("GET", url) as response:
                        if response.is_redirect:
                            url = urljoin(url, response.headers.get("location", ""))
                            continue
                        return await self._read(response)
            except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as exc:
                log.info("Image not loaded from %s: %s", _host(url), type(exc).__name__)
        return None

    @staticmethod
    async def _read(response: httpx.Response) -> bytes | None:
        kind = response.headers.get("content-type", "").split(";")[0].strip().lower()
        if response.status_code != 200 or not (
            kind.startswith("image/") or kind == "application/octet-stream"
        ):
            return None
        length = response.headers.get("content-length", "")
        if length.isdigit() and int(length) > MAX_BYTES:
            return None
        data = bytearray()
        async for chunk in response.aiter_bytes():
            data += chunk
            if len(data) > MAX_BYTES:
                return None
        return bytes(data)

    async def aclose(self) -> None:
        await self._client.aclose()


_EBAY_SIZE = re.compile(r"(?<=^https://i\.ebayimg\.com/)(.+)/s-l1600(\.\w+)$")
_AMAZON_FULL = re.compile(r"^(https://m\.media-amazon\.com/images/I/[\w+%-]+)(\.\w+)$")


def _smaller(url: str) -> str:
    """The same picture at 640 px. That is more than the comparison uses, and a fraction of the size."""
    url = _EBAY_SIZE.sub(r"\1/s-l640\2", url)
    return _AMAZON_FULL.sub(r"\1._SL640_\2", url)


def thumbnail_address(url: str) -> str:
    """The same picture at about 160 px, enough to see whether it is the same photo."""
    url = _EBAY_SIZE.sub(r"\1/s-l225\2", url)
    return _AMAZON_FULL.sub(r"\1._SL160_\2", url)


def _host(url: str) -> str:
    try:
        return urlsplit(url).hostname or "?"
    except ValueError:
        return "?"


async def _is_public_https(url: str) -> bool:
    try:
        parts = urlsplit(url)
        host, port = parts.hostname, parts.port or 443
    except ValueError:
        return False
    if parts.scheme != "https" or not host or parts.username or port != 443:
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        pass
    try:
        found = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        # Behind a proxy, names may resolve only at the proxy. Single-label names are always internal.
        return "." in host and not host.endswith(
            (".local", ".internal", ".localhost", ".lan", ".home.arpa")
        )
    return all(ipaddress.ip_address(info[4][0]).is_global for info in found)


# --------------------------------------------------------------------------- decoding


def decode(data: bytes) -> np.ndarray | None:
    """RGB pixels, at most about 1000 px on the long side, or None if this is no usable image."""
    if not data or len(data) > MAX_BYTES:
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=_FORMATS) as file:
                if file.width * file.height > MAX_PIXELS or min(file.size) < 32:
                    return None
                file.draft("RGB", (1000, 1000))  # lets the JPEG decoder skip work
                image: Image.Image = ImageOps.exif_transpose(file)
                if image.mode in ("RGBA", "LA", "PA") or "transparency" in image.info:
                    rgba = image.convert("RGBA")
                    flat = Image.new("RGB", rgba.size, "white")
                    flat.paste(rgba, mask=rgba.getchannel("A"))
                    image = flat
                image = image.convert("RGB")
                image.thumbnail((1000, 1000))
                return np.asarray(image)
    except Exception as exc:  # Pillow raises many types for damaged files
        log.info("Image could not be decoded: %s", type(exc).__name__)
        return None


def _trim(rgb: np.ndarray) -> np.ndarray:
    """Cut away a plain border, so that padding and canvas size do not matter."""
    corners = np.stack([rgb[0, 0], rgb[0, -1], rgb[-1, 0], rgb[-1, -1]]).astype(np.int16)
    border = np.median(corners, axis=0).astype(np.int16)
    if np.abs(corners - border).max() > 24:
        return rgb
    busy = np.abs(rgb.astype(np.int16) - border).max(axis=2) > 24
    rows, columns = (
        np.flatnonzero(busy.mean(axis=1) > 0.004),
        np.flatnonzero(busy.mean(axis=0) > 0.004),
    )
    if len(rows) < 24 or len(columns) < 24:
        return rgb
    return rgb[rows[0] : rows[-1] + 1, columns[0] : columns[-1] + 1]


def _square(rgb: np.ndarray, size: int) -> np.ndarray:
    height, width = rgb.shape[:2]
    scale = size / max(height, width)
    new = (max(1, round(width * scale)), max(1, round(height * scale)))
    resized = cv2.resize(rgb, new, interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_CUBIC)
    canvas = np.full((size, size, 3), 255, np.uint8)
    top, left = (size - new[1]) // 2, (size - new[0]) // 2
    canvas[top : top + new[1], left : left + new[0]] = resized
    return canvas


@dataclass(eq=False)
class Picture:
    """What the comparison needs from one image. The original pixels are not kept."""

    digest: str
    phash: int
    dhash: int
    aspect: float
    clip_input: np.ndarray  # 224 x 224 RGB, padded to a square
    work: np.ndarray  # small RGB version for keypoints
    informative: bool
    embedding: np.ndarray | None = None
    _keypoints: tuple[np.ndarray, np.ndarray] | None = field(default=None, repr=False)
    _lock: Lock = field(default_factory=Lock, repr=False)

    @property
    def legible(self) -> bool:
        """Large enough to notice a different number printed on the product."""
        return max(self.work.shape[:2]) >= 230

    def keypoints(self) -> tuple[np.ndarray, np.ndarray]:
        with self._lock:
            if self._keypoints is None:
                gray = cv2.cvtColor(self.work, cv2.COLOR_RGB2GRAY)
                points, descriptors = _detector().detectAndCompute(gray, None)  # type: ignore[attr-defined]
                if descriptors is None:
                    self._keypoints = np.empty((0, 2), np.float32), np.empty((0, 128), np.float32)
                else:
                    self._keypoints = np.array([p.pt for p in points], np.float32), descriptors  # type: ignore[assignment]
            return self._keypoints  # type: ignore[return-value]


def _bits(flags: np.ndarray) -> int:
    return int.from_bytes(np.packbits(flags.ravel()).tobytes(), "big")


def _perceptual_hash(gray: np.ndarray) -> int:
    """64 bits of the lowest frequencies: stable under scaling, compression and small edits."""
    low = cv2.dct(cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32))[
        :8, :8
    ]
    return _bits(low > np.median(low))


def _difference_hash(gray: np.ndarray) -> int:
    """64 bits that say where the picture gets brighter from left to right."""
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    return _bits(small[:, 1:] > small[:, :-1])


def _detector() -> Any:
    return cv2.SIFT_create(nfeatures=500, contrastThreshold=0.03)  # type: ignore[attr-defined]


def load_picture(data: bytes | None) -> Picture | None:
    rgb = decode(data) if data else None
    if rgb is None:
        return None
    trimmed = _trim(rgb)
    gray = cv2.cvtColor(trimmed, cv2.COLOR_RGB2GRAY)
    height, width = trimmed.shape[:2]
    scale = min(1.0, _WORK_SIZE / max(height, width))
    work = cv2.resize(
        trimmed,
        (max(1, round(width * scale)), max(1, round(height * scale))),
        interpolation=cv2.INTER_AREA,
    )
    return Picture(
        digest=hashlib.sha256(rgb.tobytes()).hexdigest(),
        phash=_perceptual_hash(gray),
        dhash=_difference_hash(gray),
        aspect=width / height,
        clip_input=_square(trimmed, CLIP_SIZE),
        work=work,
        informative=float(cv2.cvtColor(work, cv2.COLOR_RGB2GRAY).std()) > 6.0,
    )


# --------------------------------------------------------------------------- comparison


class Likeness(IntEnum):
    DIFFERENT = 0
    UNCLEAR = 1
    SIMILAR = 2
    RECOLORED = 3  # the same picture in another colour, typical for colour variants
    EDITED = 4  # the same picture, but a part differs: a badge, a watermark or another pack count
    SAME = 5


@dataclass(frozen=True)
class ImageVerdict:
    likeness: Likeness
    score: float | None
    detail: str
    strong: bool = (
        False  # Amazon's main picture is among the seller's, or at least two pictures agree
    )
    main: bool = False  # both main pictures are the same


_GRID = 64
#: Copies of one photo differ by less in nearly every cell, also after strong compression or with
#: 7 % more light. Measured on 500 real product photos.
_CELL_LIMIT = 7.0
_RECOLORED_FROM, _TOUCHED_FROM = 0.12, 0.05


def _recolored_share(a: np.ndarray, b: np.ndarray, matrix: np.ndarray | None = None) -> float:
    """Share of the product that has another colour in the second picture.

    Compares cell by cell, because one mean hides a lot: of a bed with a grey or blue headboard, most
    is white in both pictures. ``matrix`` maps points of ``a`` to points of ``b``.
    """
    height, width = b.shape[:2]
    scale = _GRID / max(height, width)
    size = (max(8, round(width * scale)), max(8, round(height * scale)))
    if matrix is None:
        first, covered = cv2.resize(a, size, interpolation=cv2.INTER_AREA), None
    else:
        onto = np.diag([size[0] / width, size[1] / height]) @ matrix
        shrink = float(np.sqrt(abs(np.linalg.det(onto[:, :2]))))
        smooth = cv2.GaussianBlur(a, (0, 0), 0.5 / max(shrink, 0.02)) if shrink < 1 else a
        first = cv2.warpAffine(smooth, onto, size, flags=cv2.INTER_LINEAR)
        covered = cv2.warpAffine(np.full(a.shape[:2], 255, np.uint8), onto, size) > 250
    second = cv2.resize(b, size, interpolation=cv2.INTER_AREA)
    one, two = (
        cv2.cvtColor(x.astype(np.float32) / 255, cv2.COLOR_RGB2LAB) for x in (first, second)
    )
    plain = [(x[..., 0] > 95) & (np.abs(x[..., 1:]).max(axis=-1) < 4) for x in (one, two)]
    product = ~(plain[0] & plain[1])
    if covered is not None:
        product &= covered
    if product.sum() < 0.02 * product.size:
        return 0.0
    # Edges move by up to a cell with the size of the picture, so the best of the nine nearest counts.
    around = np.pad(two, ((1, 1), (1, 1), (0, 0)), mode="edge")
    exposure = 1.5 + 0.075 * np.maximum(one[..., 0], two[..., 0])  # some sellers brighten photos
    distance = np.full(one.shape[:2], np.inf, np.float32)
    for top, left in np.ndindex(3, 3):
        off = one - around[top : top + size[1], left : left + size[0]]
        light = np.maximum(np.abs(off[..., 0]) - exposure, 0) * 0.6
        distance = np.minimum(distance, np.hypot(np.hypot(off[..., 1], off[..., 2]), light))
    # Where only one of them has the plain background, something was added or moved.
    changed = (distance > _CELL_LIMIT) & (plain[0] == plain[1])
    return float(changed[product].mean())


_COMPARE_SIZE = 256
_WINDOW, _STEP, _SHIFT = 28, 14, 4
_LOCAL_AGREEMENT = 0.925  # "10" against "20" printed on sample photos gave at most 0.93


def _differs_locally(a: np.ndarray, b: np.ndarray, matrix: np.ndarray | None = None) -> bool:
    """True if some spot differs, for example a printed pack count, although the pictures agree overall.

    Compares small windows by correlation, so size, compression and brightness hardly matter. ``matrix``
    maps points of ``a`` to points of ``b``. Without it, both show the same section.
    """
    height, width = b.shape[:2]
    if matrix is None:
        matrix = np.array([[width / a.shape[1], 0, 0], [0, height / a.shape[0], 0]], np.float64)
    zoom = float(np.sqrt(abs(np.linalg.det(matrix[:, :2]))))
    scale = min(1.0, _COMPARE_SIZE / max(height, width), 1.4 / max(zoom, 1e-6))
    size = (
        max(_WINDOW + 3 * _SHIFT, round(width * scale)),
        max(_WINDOW + 3 * _SHIFT, round(height * scale)),
    )
    second = cv2.cvtColor(cv2.resize(b, size, interpolation=cv2.INTER_AREA), cv2.COLOR_RGB2GRAY)
    second = cv2.GaussianBlur(second, (0, 0), 1.2)

    onto = np.diag([size[0] / width, size[1] / height]) @ matrix
    shrink = float(np.sqrt(abs(np.linalg.det(onto[:, :2]))))
    gray = cv2.cvtColor(a, cv2.COLOR_RGB2GRAY)
    if shrink < 1:
        gray = cv2.GaussianBlur(gray, (0, 0), 0.5 / max(shrink, 0.02))
    first = cv2.GaussianBlur(cv2.warpAffine(gray, onto, size), (0, 0), 1.2)
    covered = cv2.warpAffine(np.full(gray.shape, 255, np.uint8), onto, size) > 250

    padded = cv2.copyMakeBorder(second, _SHIFT, _SHIFT, _SHIFT, _SHIFT, cv2.BORDER_REPLICATE)
    weak = 0
    # The outermost pixels depend on where the plain border was cut off.
    for top in range(_SHIFT, size[1] - _WINDOW - _SHIFT + 1, _STEP):
        for left in range(_SHIFT, size[0] - _WINDOW - _SHIFT + 1, _STEP):
            area = np.s_[top : top + _WINDOW, left : left + _WINDOW]
            if not covered[area].all():
                continue
            contrast = sorted((float(first[area].std()), float(second[area].std())))
            if contrast[1] < 14:
                continue
            around = padded[top : top + _WINDOW + 2 * _SHIFT, left : left + _WINDOW + 2 * _SHIFT]
            found = (
                cv2.matchTemplate(around, first[area], cv2.TM_CCOEFF_NORMED).max()
                if contrast[0] >= 3
                else 0.0
            )
            weak += float(found) < _LOCAL_AGREEMENT
            if weak >= 2:  # windows overlap, so a real difference shows up more than once
                return True
    return False


def same_picture(a: Picture, b: Picture) -> Likeness | None:
    """SAME, EDITED or RECOLORED if both show one picture at any size or padding, else None."""
    if a.digest == b.digest:
        return Likeness.SAME
    if not (a.informative and b.informative):
        return None
    if (
        abs(np.log(a.aspect / b.aspect)) >= 0.12
        or (a.phash ^ b.phash).bit_count() > 8
        or (a.dhash ^ b.dhash).bit_count() > 12
    ):
        return None
    recolored = _recolored_share(a.work, b.work)
    if recolored > _RECOLORED_FROM:
        return Likeness.RECOLORED
    changed = recolored > _TOUCHED_FROM or _differs_locally(a.work, b.work)
    return Likeness.EDITED if changed else Likeness.SAME


@dataclass(frozen=True, slots=True)
class Thumbnail:
    """What tells from a small picture whether a larger one is worth loading."""

    phash: int
    dhash: int
    aspect: float

    @classmethod
    def of(cls, picture: Picture) -> Thumbnail:
        return cls(picture.phash, picture.dhash, picture.aspect)

    def resembles(self, other: Thumbnail) -> bool:
        """Looser than ``same_picture``, which has the last word."""
        return (
            abs(math.log(self.aspect / other.aspect)) < 0.2
            and (self.phash ^ other.phash).bit_count() <= 16
            and (self.dhash ^ other.dhash).bit_count() <= 20
        )


def aligned_picture(a: Picture, b: Picture) -> Likeness | None:
    """Finds the same picture behind crops, watermarks and new backgrounds by matching keypoints."""
    if not (a.informative and b.informative):
        return None
    points_a, desc_a = a.keypoints()
    points_b, desc_b = b.keypoints()
    if len(points_a) < 20 or len(points_b) < 20:
        return None
    pairs = cv2.BFMatcher(cv2.NORM_L2).knnMatch(desc_a, desc_b, k=2)
    good = [p[0] for p in pairs if len(p) == 2 and p[0].distance < 0.72 * p[1].distance]
    if len(good) < 16:
        return None
    src = np.array([points_a[m.queryIdx] for m in good], np.float32)
    dst = np.array([points_b[m.trainIdx] for m in good], np.float32)
    matrix, mask = cv2.estimateAffinePartial2D(
        src, dst, method=cv2.RANSAC, ransacReprojThreshold=5.0
    )
    if matrix is None or mask is None:
        return None
    inliers = mask.ravel().astype(bool)
    if inliers.sum() < 16 or inliers.mean() < 0.4:
        return None
    # A shared logo also yields keypoints. The agreement has to cover most of both products.
    shared = min(_spread(src[inliers], points_a), _spread(dst[inliers], points_b))
    if shared < 0.45:
        return None
    recolored = _recolored_share(a.work, b.work, matrix)
    if recolored > _RECOLORED_FROM:
        return Likeness.RECOLORED
    # If one of them shows much more than the other, that may be a second item. Small copies have
    # fewer keypoints of their own, and do not count as proof anyway.
    more = shared < 0.7 and a.legible and b.legible
    changed = more or recolored > _TOUCHED_FROM or _differs_locally(a.work, b.work, matrix)
    return Likeness.EDITED if changed else Likeness.SAME


def _spread(points: np.ndarray, everything: np.ndarray) -> float:
    total = float(cv2.contourArea(cv2.convexHull(everything)))
    return float(cv2.contourArea(cv2.convexHull(points))) / total if total else 0.0


def judge(
    ours: Sequence[Picture | None],
    theirs: Sequence[Picture | None],
    *,
    similar_from: float,
    different_below: float,
) -> ImageVerdict | None:
    """Compare all pictures of a listing with all pictures of a candidate. None if there is nothing to compare."""
    left = [(i, p) for i, p in enumerate(ours) if p is not None and p.informative]
    right = [(i, p) for i, p in enumerate(theirs) if p is not None and p.informative]
    if not left or not right:
        return None
    same: list[tuple[int, int]] = []
    others: set[Likeness] = set()
    for i, a in left:
        for j, b in right:
            found = same_picture(a, b)
            if found is None and ((i == 0 and j <= 1) or (j == 0 and i <= 2)):
                found = aligned_picture(a, b)
            if found is Likeness.SAME:
                same.append((i, j))
            elif found is not None:
                others.add(found)
    if same:
        if not any(ours[i].legible and theirs[j].legible for i, j in same):  # type: ignore[union-attr]
            detail = "Same picture, but too small to rule out a different pack count or label"
            return ImageVerdict(Likeness.SAME, 0.9, detail)
        main = (0, 0) in same
        # Pictures further down may be a size chart or a logo that many products have.
        strong = any(i == 0 or j == 0 for i, j in same) or (
            len({i for i, _ in same}) >= 2 and len({j for _, j in same}) >= 2
        )
        what = "The main pictures are the same" if main else "Amazon and eBay share a picture"
        return ImageVerdict(Likeness.SAME, 1.0, what, strong, main)
    if Likeness.EDITED in others:
        detail = "Same picture, but a part of it differs, for example a badge or a printed number"
        return ImageVerdict(Likeness.EDITED, 0.8, detail)
    if Likeness.RECOLORED in others:
        return ImageVerdict(
            Likeness.RECOLORED, 0.3, "Same picture, but the product has a different colour"
        )

    scores = [
        float(a.embedding @ b.embedding)
        for _, a in left
        for _, b in right
        if a.embedding is not None and b.embedding is not None
    ]
    if not scores:
        return ImageVerdict(Likeness.UNCLEAR, None, "The pictures are not identical")
    best = max(scores)
    if best >= similar_from:
        return ImageVerdict(
            Likeness.SIMILAR, best, f"The pictures look alike (similarity {best:.2f})"
        )
    if best < different_below:
        return ImageVerdict(
            Likeness.DIFFERENT, best, f"The pictures show different things (similarity {best:.2f})"
        )
    return ImageVerdict(
        Likeness.UNCLEAR, best, f"The pictures are inconclusive (similarity {best:.2f})"
    )
