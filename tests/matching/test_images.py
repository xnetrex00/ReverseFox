import asyncio
import io

import cv2
import httpx
import numpy as np
import pytest
from matching_pictures import encoded, product
from PIL import Image

from sourcefinder.matching import images
from sourcefinder.matching.images import (
    HttpImageFetcher,
    Likeness,
    aligned_picture,
    decode,
    judge,
    load_picture,
    same_picture,
)


def picture(rgb, **options):
    loaded = load_picture(encoded(rgb, **options))
    assert loaded is not None
    return loaded


def compare(a, b):
    return same_picture(a, b) or aligned_picture(a, b)


@pytest.mark.parametrize(
    "edit",
    [
        lambda p: cv2.resize(p, (180, 180), interpolation=cv2.INTER_AREA),
        lambda p: cv2.copyMakeBorder(
            p, 100, 20, 60, 200, cv2.BORDER_CONSTANT, value=(255, 255, 255)
        ),
        lambda p: p[60:560, 100:500],
        lambda p: cv2.convertScaleAbs(p, alpha=0.93, beta=6),
    ],
    ids=["smaller", "padding", "crop", "brightness"],
)
def test_edited_copies_are_recognised(edit):
    original = product()
    assert compare(picture(original), picture(edit(original), quality=70)) is Likeness.SAME


def test_same_shape_in_another_colour_is_a_variant():
    red, blue = picture(product(color=(200, 40, 40))), picture(product(color=(40, 60, 200)))
    assert compare(red, blue) is Likeness.RECOLORED
    verdict = judge([red], [blue], similar_from=0.9, different_below=0.45)
    assert verdict and verdict.likeness is Likeness.RECOLORED


@pytest.mark.parametrize("size", [600, 420])
def test_a_small_part_in_another_colour_is_noticed(size):
    """One photo for all versions, with only the handle recoloured."""

    def with_handle(color):
        rgb = product()
        return cv2.rectangle(rgb, (400, 420), (480, 520), color, -1)

    ours = picture(with_handle((30, 60, 160)))
    for color, same in (((30, 60, 160), True), ((160, 40, 40), False), ((240, 200, 30), False)):
        small = cv2.resize(with_handle(color), (size, size), interpolation=cv2.INTER_AREA)
        assert (compare(ours, picture(small)) is Likeness.SAME) is same


def test_any_picture_of_the_product_may_be_the_one_that_the_seller_shows():
    ours = picture(product(1))
    gallery = [picture(product(2)), picture(product(1))]
    verdict = judge([ours], gallery, similar_from=0.9, different_below=0.45)
    assert verdict and verdict.likeness is Likeness.SAME and verdict.strong


def labelled(text):
    rgb = product()
    cv2.rectangle(rgb, (140, 400), (460, 500), (255, 255, 255), -1)
    return cv2.putText(rgb, text, (150, 470), cv2.FONT_HERSHEY_SIMPLEX, 1.7, (0, 0, 0), 5)


@pytest.mark.parametrize("size", [600, 420])
def test_another_printed_count_is_noticed(size):
    ours = picture(labelled("10 STK"))
    same = picture(cv2.resize(labelled("10 STK"), (size, size), interpolation=cv2.INTER_AREA))
    other = picture(cv2.resize(labelled("20 STK"), (size, size), interpolation=cv2.INTER_AREA))
    assert compare(ours, same) is Likeness.SAME
    assert compare(ours, other) is Likeness.EDITED
    verdict = judge([ours], [other], similar_from=0.9, different_below=0.45)
    assert verdict and not verdict.strong


def test_thumbnail_is_too_small_for_a_strong_verdict():
    small = picture(cv2.resize(product(), (160, 160), interpolation=cv2.INTER_AREA))
    verdict = judge([picture(product())], [small], similar_from=0.9, different_below=0.45)
    assert verdict and not verdict.strong


def test_other_products_are_not_the_same():
    pictures = [picture(product(seed)) for seed in range(1, 7)]
    for i, a in enumerate(pictures):
        for b in pictures[i + 1 :]:
            assert compare(a, b) is not Likeness.SAME


def test_blank_pictures_prove_nothing():
    blank = picture(np.full((300, 300, 3), 250, np.uint8))
    assert judge([blank], [blank], similar_from=0.9, different_below=0.45) is None


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"not an image",
        b"\xff\xd8\xff\xe0broken",
        encoded(product())[:900],
        b"<svg xmlns='http://www.w3.org/2000/svg'/>",
    ],
)
def test_damaged_files(data):
    decode(data)
    assert data[:2] == b"\xff\xd8" or load_picture(data) is None


def test_huge_and_tiny_pictures_are_refused(monkeypatch):
    assert decode(encoded(np.zeros((8, 8, 3), np.uint8), "PNG")) is None
    monkeypatch.setattr(images, "MAX_PIXELS", 1000)
    assert decode(encoded(product(), "PNG")) is None


def test_transparent_background_becomes_white():
    rgba = np.dstack([product(), np.full((600, 600), 255, np.uint8)])
    rgba[:80, :, 3] = 0
    rgba[:80, :, :3] = 0
    out = io.BytesIO()
    Image.fromarray(rgba).save(out, "PNG")
    pixels = decode(out.getvalue())
    assert pixels is not None and pixels[0, 0].tolist() == [255, 255, 255]


# --- download


def fetch(url, handler):
    async def run():
        fetcher = HttpImageFetcher(transport=httpx.MockTransport(handler))
        try:
            return await fetcher.fetch(url)
        finally:
            await fetcher.aclose()

    return asyncio.run(run())


@pytest.fixture
def public_dns(monkeypatch):
    async def always(url):
        return url.startswith("https://img.example")

    monkeypatch.setattr(images, "_is_public_https", always)


def test_download(public_dns):
    data = encoded(product())
    assert (
        fetch(
            "https://img.example/a.jpg",
            lambda _: httpx.Response(200, content=data, headers={"content-type": "image/jpeg"}),
        )
        == data
    )


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, content=b"<html>", headers={"content-type": "text/html"}),
        httpx.Response(404),
        httpx.Response(302, headers={"location": "https://192.168.1.1/a.jpg"}),
        httpx.Response(200, headers={"content-type": "image/jpeg", "content-length": "99999999"}),
    ],
    ids=["html", "missing", "redirect to private address", "too large"],
)
def test_refused_answers(public_dns, response):
    assert fetch("https://img.example/a.jpg", lambda _: response) is None


def test_file_without_length_is_cut_off(public_dns, monkeypatch):
    monkeypatch.setattr(images, "MAX_BYTES", 1000)

    async def endless():
        while True:
            yield b"x" * 600

    assert (
        fetch(
            "https://img.example/a.jpg",
            lambda _: httpx.Response(200, content=endless(), headers={"content-type": "image/png"}),
        )
        is None
    )


def test_network_failure(public_dns):
    def fail(request):
        raise httpx.ConnectTimeout("slow", request=request)

    assert fetch("https://img.example/a.jpg", fail) is None


@pytest.mark.parametrize(
    "url",
    [
        "http://i.ebayimg.com/a.jpg",
        "https://127.0.0.1/a.jpg",
        "https://10.0.0.5/a",
        "https://[::1]/a",
        "https://localhost/a",
        "https://user:pw@i.ebayimg.com/a",
        "https://i.ebayimg.com:8443/a",
        "file:///etc/passwd",
        "ftp://x/y",
        "",
        "https://",
    ],
)
def test_forbidden_addresses(url):
    assert asyncio.run(images._is_public_https(url)) is False
