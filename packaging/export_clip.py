"""Build step: turn the published OpenCLIP checkpoint into the small ONNX file that the app loads.

    uv run --isolated --no-project --with-requirements packaging/export_requirements.txt \\
        python packaging/export_clip.py --out models/openclip-vit-b-32-visual-fp16.onnx

Only the build needs PyTorch. The checkpoint comes from the OpenCLIP project's own GitHub release
and is checked against its SHA-256 before it is opened.
"""

from __future__ import annotations

import argparse
import hashlib
import pickle
import sys
import tempfile
import types
import urllib.request
from pathlib import Path
from typing import Any

URL = (
    "https://github.com/mlfoundations/open_clip/releases/download/v0.2-weights/"
    "vit_b_32-quickgelu-laion400m_e32-46683a32.pt"
)
SHA256 = "46683a32721d5c68911153698992361285d20ca690bb4f317c11e45c03d798fa"
ARCHITECTURE = "ViT-B-32-quickgelu"


def checked_download(target: Path) -> Path:
    if not target.is_file():
        print(f"Downloading {URL}")
        urllib.request.urlretrieve(URL, target)
    digest = hashlib.sha256()
    with target.open("rb") as file:
        while chunk := file.read(1 << 20):
            digest.update(chunk)
    if digest.hexdigest() != SHA256:
        sys.exit(f"Wrong checksum for {target}: {digest.hexdigest()}")
    return target


class _TensorsOnly(pickle.Unpickler):
    """The checkpoint is an old pickle file. Let it build tensors and dictionaries, nothing else."""

    def find_class(self, module: str, name: str) -> Any:
        allowed = {
            "collections": {"OrderedDict"},
            "torch._utils": {"_rebuild_tensor_v2", "_rebuild_parameter"},
            "torch": {"FloatStorage", "HalfStorage", "LongStorage", "DoubleStorage", "IntStorage"},
        }
        if name in allowed.get(module, ()):
            return super().find_class(module, name)
        raise pickle.UnpicklingError(f"Refused to load {module}.{name}")


def load_weights(path: Path) -> dict[str, Any]:
    import torch

    reader = types.SimpleNamespace(
        __name__="tensors_only",
        Unpickler=_TensorsOnly,
        load=lambda f, **k: _TensorsOnly(f, **k).load(),
    )
    state = torch.load(path, map_location="cpu", weights_only=False, pickle_module=reader)
    state = state.get("state_dict", state)
    return {k.removeprefix("module."): v for k, v in state.items()}


def store_weights_as_fp16(graph: Any) -> None:
    """Halve the file. Loading widens the weights to fp32 once, so CPUs run at full speed."""
    import numpy as np
    import onnx
    from onnx import numpy_helper

    casts = []
    for tensor in list(graph.graph.initializer):
        if tensor.data_type != onnx.TensorProto.FLOAT or int(np.prod(tensor.dims)) < 256:
            continue
        name = tensor.name
        small = numpy_helper.from_array(
            numpy_helper.to_array(tensor).astype(np.float16), name + "_fp16"
        )
        graph.graph.initializer.remove(tensor)
        graph.graph.initializer.append(small)
        casts.append(onnx.helper.make_node("Cast", [small.name], [name], to=onnx.TensorProto.FLOAT))
    for node in reversed(casts):
        graph.graph.node.insert(0, node)


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--checkpoint", type=Path, help="reuse a checkpoint that is already on disk"
    )
    args = parser.parse_args()

    import numpy as np
    import onnx
    import onnxruntime as ort
    import open_clip
    import torch

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as folder:
        checkpoint = checked_download(args.checkpoint or Path(folder) / "openclip.pt")
        model = open_clip.create_model(ARCHITECTURE, pretrained=None, device="cpu").eval()
        model.load_state_dict(load_weights(checkpoint))
        visual = model.visual.float()
        visual.output_tokens = False
        plain = Path(folder) / "visual.onnx"
        torch.onnx.export(
            visual,
            (torch.zeros(2, 3, 224, 224),),
            str(plain),
            input_names=["image"],
            output_names=["embedding"],
            dynamic_axes={"image": {0: "batch"}, "embedding": {0: "batch"}},
            opset_version=17,
            dynamo=False,
        )
        graph = onnx.load(str(plain))
        store_weights_as_fp16(graph)
        onnx.save(graph, str(args.out))

        images = torch.from_numpy(
            np.random.default_rng(0).normal(size=(5, 3, 224, 224)).astype(np.float32)
        )
        with torch.inference_mode():
            expected = visual(images).numpy()
    session = ort.InferenceSession(str(args.out), providers=["CPUExecutionProvider"])
    actual = session.run(None, {"image": images.numpy()})[0]
    cosine = (
        (expected * actual).sum(1)
        / np.linalg.norm(expected, axis=1)
        / np.linalg.norm(actual, axis=1)
    )
    if cosine.min() < 0.999:
        sys.exit(f"The exported model deviates from OpenCLIP (cosine {cosine.min():.5f})")
    digest = hashlib.sha256(args.out.read_bytes()).hexdigest()
    size = args.out.stat().st_size / 1e6
    print(f"{args.out}: {size:.0f} MB, cosine to OpenCLIP {cosine.min():.6f}, sha256 {digest}")


if __name__ == "__main__":
    main()
