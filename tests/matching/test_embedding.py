import numpy as np
import pytest

from sourcefinder.matching import embedding
from sourcefinder.matching.embedding import Embedder

IMAGES = [np.full((224, 224, 3), i, np.uint8) for i in range(20)]


class FakeBackend:
    """Fails like a graphics card whose memory holds only ``capacity`` pictures."""

    def __init__(self, device, capacity=1000, error="CUDA out of memory"):
        self.device = "cpu" if device == "cpu" else "cuda"
        self.capacity, self.error, self.batches = capacity, error, []

    def encode(self, batch):
        self.batches.append(len(batch))
        if self.device == "cuda" and len(batch) > self.capacity:
            raise RuntimeError(self.error)
        return np.stack([[image.mean() + 5, 1.0, 0.0] for image in batch])


def expected():
    return Embedder(lambda d: FakeBackend("cpu"), "cpu").embed(IMAGES)


def test_vectors_have_unit_length_and_keep_their_order():
    vectors = expected()
    assert vectors.shape == (20, 3)
    np.testing.assert_allclose(np.linalg.norm(vectors, axis=1), 1, rtol=1e-5)
    assert len(np.unique(vectors[:, 0])) == 20


def test_batch_shrinks_when_gpu_memory_is_full():
    embedder = Embedder(lambda d: FakeBackend(d, capacity=5), "cuda", batch_size=16)
    np.testing.assert_allclose(embedder.embed(IMAGES), expected())
    assert embedder.device == "cuda" and embedder.batch_size == 4


def test_cpu_takes_over_when_even_one_picture_does_not_fit():
    embedder = Embedder(lambda d: FakeBackend(d, capacity=0), "cuda", batch_size=8)
    np.testing.assert_allclose(embedder.embed(IMAGES), expected())
    assert embedder.device == "cpu"


def test_cpu_takes_over_after_a_driver_failure():
    embedder = Embedder(
        lambda d: FakeBackend(d, capacity=0, error="device removed"), "cuda", batch_size=8
    )
    np.testing.assert_allclose(embedder.embed(IMAGES), expected())
    assert embedder.device == "cpu"


def test_cpu_failure_is_reported():
    class Broken(FakeBackend):
        def encode(self, batch):
            raise RuntimeError("broken")

    with pytest.raises(RuntimeError, match="broken"):
        Embedder(lambda d: Broken("cpu"), "cpu").embed(IMAGES)


def test_no_model_file_means_no_embedder(monkeypatch):
    monkeypatch.setattr(embedding, "model_path", lambda: None)
    assert embedding.create_embedder() is None


@pytest.fixture
def cards(monkeypatch, tmp_path):
    """The devices that models were made for, one entry per model."""
    made = []

    def backend(path, device):
        made.append(device)
        return FakeBackend(device)

    monkeypatch.setenv("SOURCEFINDER_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(embedding, "model_path", lambda: tmp_path / "model.onnx")
    monkeypatch.setattr(embedding, "OnnxBackend", backend)
    monkeypatch.setattr(embedding, "_notes", set())
    monkeypatch.setattr(embedding.atexit, "register", lambda *_, **__: None)
    return made


def test_a_scan_and_the_check_of_stored_results_share_one_model(cards):
    first = embedding.create_embedder("cpu")
    assert embedding.create_embedder("cpu") is first
    del first
    assert embedding.create_embedder("cpu") is not None
    assert cards == ["cpu", "cpu"]


def test_after_a_crash_with_the_graphics_card_the_cpu_is_used(cards):
    for _ in range(2):  # the same run of the app may load the model again
        assert embedding.create_embedder("cuda").device == "cuda"
    embedding._notes.clear()  # the next run, and the last one did not end properly
    assert embedding.create_embedder("cuda").device == "cpu"
    assert cards == ["cuda", "cuda", "cpu"]


@pytest.mark.skipif(
    embedding.model_path() is None, reason="the OpenCLIP model file is not installed"
)
def test_real_model():
    embedder = embedding.create_embedder("cpu", 4)
    assert embedder is not None
    vectors = embedder.embed(IMAGES[:3])
    assert vectors.shape == (3, 512)
