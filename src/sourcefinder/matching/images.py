"""Safe loading of untrusted product images, and comparison without a neural network."""

from __future__ import annotations

import asyncio
import hashlib
import io
import ipaddress
import logging
import socket
import warnings
from collections.abc import Sequence
from dataclasses import dataclass, field
from enum import IntEnum
from threading import Lock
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

    def __init__(self, concurrency: int = 16, timeout: float = 15.0, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._client = httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=False,
            limits=httpx.Limits(max_connections=concurrency),
            headers={"Accept": "image/jpeg,image/png,image/webp,image/*;q=0.5"},
            transport=transport,
        )
        self._slots = asyncio.Semaphore(concurrency)

    async def fetch(self, url: str) -> bytes | None:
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
        if response.status_code != 200 or not (kind.startswith("image/") or kind == "application/octet-stream"):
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
        return "." in host and not host.endswith((".local", ".internal", ".localhost", ".lan", ".home.arpa"))
    return all(ipaddress.ip_address(info[4][0]).is_global for info in found)


# --------------------------------------------------------------------------- decoding


def decode(data: bytes) -> np.ndarray | None:
    """RGB pixels, at most about 1000 px on the long side, or None if this is no usable image."""
    if not data or len(data) > MAX_BYTES:
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(io.BytesIO(data), formats=_FORMATS) as image:
                if image.width * image.height > MAX_PIXELS or min(image.size) < 32:
                    return None
                image.draft("RGB", (1000, 1000))  # lets the JPEG decoder skip work
                image = ImageOps.exif_transpose(image)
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
    rows, columns = np.flatnonzero(busy.mean(axis=1) > 0.004), np.flatnonzero(busy.mean(axis=0) > 0.004)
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
    lab: np.ndarray  # 24 x 24 colour thumbnail of the trimmed image
    clip_input: np.ndarray  # 224 x 224 RGB, padded to a square
    work: np.ndarray  # small RGB version for keypoints
    informative: bool
    embedding: np.ndarray | None = None
    _keypoints: tuple[np.ndarray, np.ndarray] | None = field(default=None, repr=False)
    _lock: Lock = field(default_factory=Lock, repr=False)

    def keypoints(self) -> tuple[np.ndarray, np.ndarray]:
        with self._lock:
            if self._keypoints is None:
                gray = cv2.cvtColor(self.work, cv2.COLOR_RGB2GRAY)
                points, descriptors = cv2.SIFT_create(nfeatures=500, contrastThreshold=0.03).detectAndCompute(gray, None)  # type: ignore[attr-defined]
                if descriptors is None:
                    self._keypoints = np.empty((0, 2), np.float32), np.empty((0, 128), np.float32)
                else:
                    self._keypoints = np.float32([p.pt for p in points]), descriptors  # type: ignore[assignment]
            return self._keypoints  # type: ignore[return-value]


def _bits(flags: np.ndarray) -> int:
    return int.from_bytes(np.packbits(flags.ravel()).tobytes(), "big")


def _perceptual_hash(gray: np.ndarray) -> int:
    """64 bits of the lowest frequencies: stable under scaling, compression and small edits."""
    low = cv2.dct(cv2.resize(gray, (32, 32), interpolation=cv2.INTER_AREA).astype(np.float32))[:8, :8]
    return _bits(low > np.median(low))


def _difference_hash(gray: np.ndarray) -> int:
    """64 bits that say where the picture gets brighter from left to right."""
    small = cv2.resize(gray, (9, 8), interpolation=cv2.INTER_AREA)
    return _bits(small[:, 1:] > small[:, :-1])


def load_picture(data: bytes | None) -> Picture | None:
    rgb = decode(data) if data else None
    if rgb is None:
        return None
    trimmed = _trim(rgb)
    gray = cv2.cvtColor(trimmed, cv2.COLOR_RGB2GRAY)
    height, width = trimmed.shape[:2]
    scale = min(1.0, _WORK_SIZE / max(height, width))
    work = cv2.resize(trimmed, (max(1, round(width * scale)), max(1, round(height * scale))), interpolation=cv2.INTER_AREA)
    lab = cv2.cvtColor(cv2.resize(trimmed, (24, 24), interpolation=cv2.INTER_AREA), cv2.COLOR_RGB2LAB).astype(np.float32)
    return Picture(
        digest=hashlib.sha256(rgb.tobytes()).hexdigest(),
        phash=_perceptual_hash(gray),
        dhash=_difference_hash(gray),
        aspect=width / height,
        lab=lab,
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
    SAME = 4


@dataclass(frozen=True)
class ImageVerdict:
    likeness: Likeness
    score: float | None
    detail: str
    strong: bool = False  # the main pictures agree, or at least two pictures do


_CHROMA_LIMIT = 11.0


def _chroma_distance(a: np.ndarray, b: np.ndarray) -> float:
    """Mean colour difference where either picture is coloured or dark, i.e. on the product itself."""
    relevant = (a[..., 0] < 235) | (b[..., 0] < 235)
    if not relevant.any():
        return 0.0
    chroma = np.linalg.norm(a[..., 1:] - b[..., 1:], axis=-1)[relevant].mean()
    light = abs(float(np.median(a[..., 0][relevant]) - np.median(b[..., 0][relevant])))
    return float(max(chroma, (light - 25) * 0.5))


def same_picture(a: Picture, b: Picture) -> Likeness | None:
    """SAME or RECOLORED if both show one picture (any resolution, padding, small edits), else None."""
    if a.digest == b.digest:
        return Likeness.SAME
    if not (a.informative and b.informative):
        return None
    if abs(np.log(a.aspect / b.aspect)) < 0.12 and (a.phash ^ b.phash).bit_count() <= 8 and (a.dhash ^ b.dhash).bit_count() <= 12:
        return Likeness.RECOLORED if _chroma_distance(a.lab, b.lab) > _CHROMA_LIMIT else Likeness.SAME
    return None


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
    src = np.float32([points_a[m.queryIdx] for m in good])
    dst = np.float32([points_b[m.trainIdx] for m in good])
    matrix, mask = cv2.estimateAffinePartial2D(src, dst, method=cv2.RANSAC, ransacReprojThreshold=5.0)
    if matrix is None or mask is None:
        return None
    inliers = mask.ravel().astype(bool)
    if inliers.sum() < 16 or inliers.mean() < 0.4:
        return None
    # A shared logo also yields keypoints. The agreement has to cover most of both products.
    if _spread(src[inliers], points_a) < 0.45 or _spread(dst[inliers], points_b) < 0.45:
        return None
    colors_a, colors_b = _colors_at(a.work, src[inliers]), _colors_at(b.work, dst[inliers])
    shift = float(np.median(np.linalg.norm(colors_a[:, 1:] - colors_b[:, 1:], axis=1)))
    return Likeness.RECOLORED if shift > _CHROMA_LIMIT else Likeness.SAME


def _spread(points: np.ndarray, everything: np.ndarray) -> float:
    total = float(cv2.contourArea(cv2.convexHull(everything)))
    return float(cv2.contourArea(cv2.convexHull(points))) / total if total else 0.0


def _colors_at(rgb: np.ndarray, points: np.ndarray) -> np.ndarray:
    lab = cv2.cvtColor(cv2.GaussianBlur(rgb, (0, 0), 3), cv2.COLOR_RGB2LAB).astype(np.float32)
    x = np.clip(points[:, 0].astype(int), 0, rgb.shape[1] - 1)
    y = np.clip(points[:, 1].astype(int), 0, rgb.shape[0] - 1)
    return lab[y, x]


def judge(
    ours: Sequence[Picture | None], theirs: Sequence[Picture | None], *, similar_from: float, different_below: float
) -> ImageVerdict | None:
    """Compare all pictures of a listing with all pictures of a candidate. None if there is nothing to compare."""
    left = [(i, p) for i, p in enumerate(ours) if p is not None and p.informative]
    right = [(i, p) for i, p in enumerate(theirs) if p is not None and p.informative]
    if not left or not right:
        return None
    same: list[tuple[int, int]] = []
    recolored = False
    for i, a in left:
        for j, b in right:
            found = same_picture(a, b)
            if found is None and i == 0 and j <= 1:
                found = aligned_picture(a, b)
            if found is Likeness.SAME:
                same.append((i, j))
            recolored |= found is Likeness.RECOLORED
    if same:
        strong = (0, 0) in same or (len({i for i, _ in same}) >= 2 and len({j for _, j in same}) >= 2)
        what = "The main pictures are the same" if (0, 0) in same else f"{len(same)} matching picture pair(s)"
        return ImageVerdict(Likeness.SAME, 1.0, what, strong)
    if recolored:
        return ImageVerdict(Likeness.RECOLORED, 0.3, "Same picture, but the product has a different colour")

    scores = [float(a.embedding @ b.embedding) for _, a in left for _, b in right
              if a.embedding is not None and b.embedding is not None]
    if not scores:
        return ImageVerdict(Likeness.UNCLEAR, None, "The pictures are not identical")
    best = max(scores)
    if best >= similar_from:
        return ImageVerdict(Likeness.SIMILAR, best, f"The pictures look alike (similarity {best:.2f})")
    if best < different_below:
        return ImageVerdict(Likeness.DIFFERENT, best, f"The pictures show different things (similarity {best:.2f})")
    return ImageVerdict(Likeness.UNCLEAR, best, f"The pictures are inconclusive (similarity {best:.2f})")
