# ruff: noqa: E501
"""OpenCLIP image embeddings through ONNX Runtime, on the CPU unless the user wants the graphics card.

A fault in a graphics driver ends the whole app, without an error that Python could catch. Version 0.6.0
used the card by itself and may have been closed that way.

The model file is the image encoder of OpenCLIP ViT-B-32 (LAION-400M). ``packaging/export_clip.py`` makes it.
"""

from __future__ import annotations

import atexit
import importlib.util
import logging
import os
import weakref
from collections.abc import Callable, Sequence
from pathlib import Path
from threading import Lock
from typing import Protocol

import numpy as np

import sourcefinder

from ..config import data_dir

log = logging.getLogger(__name__)

MODEL_FILE = "openclip-vit-b-32-visual-fp16.onnx"
_MEAN = np.array([0.48145466, 0.4578275, 0.40821073], np.float32)
_STD = np.array([0.26862954, 0.26130258, 0.27577711], np.float32)


def model_path() -> Path | None:
    """The user's own file wins over the one that the installer ships. None if there is neither."""
    for folder in (data_dir() / "models", Path(sourcefinder.__file__).parent / "models"):
        if (folder / MODEL_FILE).is_file():
            return folder / MODEL_FILE
    return None


# --------------------------------------------------------------------------- backends


class Backend(Protocol):
    device: str

    def encode(self, batch: np.ndarray) -> np.ndarray:
        """float32 NCHW in, one raw embedding per image out."""
        ...


class OnnxBackend:
    def __init__(self, path: Path, device: str) -> None:
        import onnxruntime as ort  # type: ignore[import-untyped]

        available = ort.get_available_providers()
        gpu = [p for p in ("CUDAExecutionProvider", "DmlExecutionProvider") if p in available]
        if device == "cuda" and not gpu:
            log.warning("No GPU provider in ONNX Runtime, using the CPU")
        wanted = gpu if device == "cuda" else []
        options = ort.SessionOptions()
        # The window, the browser and the rest of the scan need the processor, too.
        options.intra_op_num_threads = max(1, (os.cpu_count() or 2) // 2)
        options.add_session_config_entry("session.intra_op.allow_spinning", "0")
        if "DmlExecutionProvider" in wanted:  # both are required by DirectML
            options.enable_mem_pattern = False
            options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        self._session = ort.InferenceSession(
            str(path), options, providers=[*wanted, "CPUExecutionProvider"]
        )
        used = self._session.get_providers()[0]
        self.device = {"CUDAExecutionProvider": "cuda", "DmlExecutionProvider": "directml"}.get(
            used, "cpu"
        )
        spec = self._session.get_inputs()[0]
        self._input = spec.name
        self._fixed_batch = spec.shape[0] if isinstance(spec.shape[0], int) else None

    def encode(self, batch: np.ndarray) -> np.ndarray:
        if self._fixed_batch and self._fixed_batch != len(batch):
            if self._fixed_batch != 1:
                raise RuntimeError(f"The model file accepts only batches of {self._fixed_batch}")
            return np.concatenate([self.encode(image[None]) for image in batch])
        return self._session.run(None, {self._input: batch})[0]


def _is_out_of_memory(error: BaseException) -> bool:
    text = f"{type(error).__name__} {error}".lower()
    return any(
        s in text
        for s in (
            "out of memory",
            "outofmemory",
            "not enough memory",
            "887a0005",
            "8007000e",
            "failed to allocate",
            "bad_alloc",
            "bad allocation",
        )
    )


class Embedder:
    """Batched embeddings. Halves the batch when GPU memory runs out and finally moves to the CPU."""

    def __init__(
        self, make_backend: Callable[[str], Backend], device: str = "cpu", batch_size: int = 32
    ) -> None:
        self._lock = Lock()
        self._make_backend = make_backend
        self._backend = make_backend(device)
        self._batch_size = max(1, batch_size)

    @property
    def device(self) -> str:
        return self._backend.device

    @property
    def batch_size(self) -> int:
        return self._batch_size

    def embed(self, images: Sequence[np.ndarray]) -> np.ndarray:
        """Unit-length embeddings for 224 x 224 RGB uint8 images. One caller at a time."""
        with self._lock:
            return self._embed(images)

    def _embed(self, images: Sequence[np.ndarray]) -> np.ndarray:
        results: list[np.ndarray] = []
        start = 0
        while start < len(images):
            chunk = images[start : start + self._batch_size]
            batch = ((np.stack(chunk).astype(np.float32) / 255 - _MEAN) / _STD).transpose(
                0, 3, 1, 2
            )
            try:
                raw = np.asarray(self._backend.encode(batch), np.float32)
            except Exception as error:
                if not self._recover(error, len(chunk)):
                    raise
                continue
            results.append(raw / np.maximum(np.linalg.norm(raw, axis=1, keepdims=True), 1e-9))
            start += len(chunk)
        return np.concatenate(results) if results else np.empty((0, 0), np.float32)

    def _recover(self, error: Exception, used: int) -> bool:
        if self.device == "cpu":
            return False
        if _is_out_of_memory(error) and used > 1:
            self._batch_size = max(1, used // 2)
            log.warning("GPU memory is full, continuing with batches of %d", self._batch_size)
            return True
        log.warning("The GPU failed (%s), continuing on the CPU", type(error).__name__)
        self._backend = self._make_backend("cpu")
        return True


#: The models in use. A scan and the check of stored results share one.
_loaded: weakref.WeakValueDictionary[tuple[str, int], Embedder] = weakref.WeakValueDictionary()
_loading = Lock()
#: Written by this run of the app.
_notes: set[Path] = set()


def create_embedder(device: str = "cpu", batch_size: int = 32) -> Embedder | None:
    """None without the model file or ONNX Runtime: hashes, keypoints and text then have to do."""
    path = model_path()
    if path is None or importlib.util.find_spec("onnxruntime") is None:
        log.info("No image model installed, comparing pictures without it")
        return None
    with _loading:
        if (embedder := _loaded.get((device, batch_size))) is not None:
            return embedder
        try:
            embedder = Embedder(lambda d: OnnxBackend(path, d), _without_crash(device), batch_size)
            embedder.embed([np.zeros((224, 224, 3), np.uint8)])
        except Exception as error:
            log.warning("Image model not usable: %s", error)
            return None
        _loaded[device, batch_size] = embedder
    log.info("Image model ready on %s", embedder.device)
    return embedder


def _without_crash(device: str) -> str:
    """The CPU if this version of the app has ended with the graphics card in use and never let go of it.

    Otherwise a faulty driver would close the app at every start, before the setting can be changed.
    """
    if device != "cuda":
        return device
    note = data_dir() / "graphics-card-in-use.txt"
    if note in _notes:
        return device
    if note.is_file() and note.read_text("utf-8") == sourcefinder.__version__:
        log.warning(
            "The app did not end properly with the graphics card in use, so it uses the CPU"
        )
        return "cpu"
    note.write_text(sourcefinder.__version__, "utf-8")
    atexit.register(note.unlink, missing_ok=True)
    _notes.add(note)
    return device
