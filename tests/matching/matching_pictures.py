"""Made-up product pictures for the tests."""

import io

import cv2
import numpy as np
from PIL import Image


def product(seed=1, color=(200, 40, 40), size=600):
    """A made-up product picture with enough structure for keypoints."""
    rng = np.random.default_rng(seed)
    img = np.full((size, size, 3), 255, np.uint8)
    cv2.rectangle(img, (120, 80), (480, 520), color, -1)
    for _ in range(45):
        x, y = rng.integers(130, 440), rng.integers(90, 490)
        shade = tuple(int(c * rng.uniform(0.35, 0.95)) for c in color)
        cv2.rectangle(
            img,
            (int(x), int(y)),
            (int(x + rng.integers(8, 40)), int(y + rng.integers(6, 28))),
            shade,
            -1,
        )
    cv2.putText(img, f"MODEL {seed}", (150, 300), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (250, 250, 250), 4)
    return img


def encoded(rgb, kind="JPEG", **options):
    out = io.BytesIO()
    Image.fromarray(rgb).save(out, kind, **options)
    return out.getvalue()
