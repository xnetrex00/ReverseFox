"""Entry point of the packaged app.

``SourceFinder.exe --check-bundle REPORT`` does not open the app. It checks that the package
is complete, writes the findings to REPORT as JSON and exits with 0 or 1. The build runs it,
because a module or file missing from the package only shows up when it is used.
"""

from __future__ import annotations

import importlib
import json
import multiprocessing
import pkgutil
import sys
import tempfile
import time
import traceback
from collections.abc import Callable
from pathlib import Path
from typing import Any


def _modules() -> dict[str, Any]:
    """Import every module of the app, including those it loads only when needed."""
    import sourcefinder

    names = ["sourcefinder"]
    names += [m.name for m in pkgutil.walk_packages(sourcefinder.__path__, "sourcefinder.")]
    for name in names:
        if not name.endswith("__main__"):
            importlib.import_module(name)
    return {"version": sourcefinder.__version__, "count": len(names)}


def _qt() -> dict[str, Any]:
    from PySide6.QtCore import qVersion
    from PySide6.QtGui import QImageReader
    from PySide6.QtWidgets import QApplication, QLabel

    app = QApplication.instance() or QApplication(["SourceFinder"])
    label = QLabel("SourceFinder")
    label.show()
    app.processEvents()
    label.close()
    formats = sorted(bytes(f.data()).decode() for f in QImageReader.supportedImageFormats())
    if missing := {"jpeg", "png"} - set(formats):
        raise RuntimeError(f"Image formats missing: {missing}")
    return {"version": qVersion(), "platform": app.platformName(), "formats": formats}


def _images() -> dict[str, Any]:
    import io

    import cv2
    import numpy as np
    from PIL import Image

    image = Image.fromarray(np.arange(64 * 64 * 3, dtype=np.uint8).reshape(64, 64, 3))
    for name in ("JPEG", "PNG", "WEBP"):
        buffer = io.BytesIO()
        image.save(buffer, name)
        if cv2.imdecode(np.frombuffer(buffer.getvalue(), np.uint8), cv2.IMREAD_COLOR) is None:
            raise RuntimeError(f"OpenCV cannot read {name}")
        Image.open(io.BytesIO(buffer.getvalue())).load()
    return {"opencv": cv2.__version__}


def _https() -> dict[str, Any]:
    """Certificates have to be in the package. Sends nothing."""
    import httpx

    httpx.Client().close()
    return {"httpx": httpx.__version__}


def _onnx() -> dict[str, Any]:
    """Run the image model on the CPU, and on the GPU if this computer has one."""
    import numpy as np
    import onnxruntime

    import sourcefinder

    available = onnxruntime.get_available_providers()
    if sys.platform != "win32":
        return {"skipped": "Windows only"}
    if "DmlExecutionProvider" not in available:
        raise RuntimeError(f"GPU support missing, only {available}")
    models = list((Path(sourcefinder.__file__).parent / "models").glob("*.onnx"))
    if len(models) != 1:
        raise RuntimeError(f"Expected one model in the package, found {models}")
    images = np.random.default_rng(0).normal(size=(8, 3, 224, 224)).astype(np.float32)
    outputs, result = {}, {"version": onnxruntime.__version__, "model": models[0].name}
    for provider in ("CPUExecutionProvider", "DmlExecutionProvider"):
        try:
            session = onnxruntime.InferenceSession(str(models[0]), providers=[provider])
            if session.get_providers()[0] != provider:
                raise RuntimeError("not usable here")
            session.run(None, {"image": images})
            started = time.monotonic()
            outputs[provider] = session.run(None, {"image": images})[0]
            milliseconds = (time.monotonic() - started) * 1000 / len(images)
            result[provider] = f"{milliseconds:.1f} ms per image"
        except Exception as exc:
            if provider == "CPUExecutionProvider":
                raise
            result[provider] = f"not available: {exc}"
    if len(outputs) == 2:
        cpu, gpu = (o / np.linalg.norm(o, axis=1, keepdims=True) for o in outputs.values())
        if (cosine := float((cpu * gpu).sum(1).min())) < 0.999:
            raise RuntimeError(f"GPU and CPU results differ (cosine {cosine:.4f})")
        result["cosine"] = f"{cosine:.5f}"
    return result


def _credentials() -> dict[str, Any]:
    """Write, read and delete a value in the system's store, under a name of its own."""
    if sys.platform != "win32":
        return {"skipped": "Windows only"}
    from keyring.backends.Windows import WinVaultKeyring

    store, service = WinVaultKeyring(), "SourceFinder package check"
    store.set_password(service, "check", "value")
    try:
        if store.get_password(service, "check") != "value":
            raise RuntimeError("Windows Credential Manager returned another value")
    finally:
        store.delete_password(service, "check")
    return {}


def _demo_scan() -> dict[str, Any]:
    """Scan a synthetic store from start to export and compare with its known answers."""
    from sourcefinder.app import create_controller
    from sourcefinder.models import ResultQuery, ResultView, ScanState
    from sourcefinder.providers.demo import demo_truth

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        controller = create_controller(database=Path(folder) / "check.db")
        try:
            started = time.monotonic()
            scans = controller.start(["demo:100"], demo=True)
            while (progress := controller.progress(scans)) is None or progress.state.is_active:
                if time.monotonic() - started > 120:
                    raise TimeoutError(f"Demo scan not finished after 120 s: {progress}")
                time.sleep(0.1)
            seconds = time.monotonic() - started
            if progress.state is not ScanState.COMPLETED or progress.scanned != 100:
                raise RuntimeError(f"Demo scan ended as {progress}")
            rows = controller.results(ResultQuery(tuple(scans), ResultView.LINKS), limit=1000)
            wrong = [r.listing_id for r in rows if r.asin != demo_truth(r.listing_id)]
            export = Path(folder) / "links.csv"
            controller.export(export, scan_ids=scans)
            links = export.read_text("utf-8").split()
        finally:
            controller.shutdown()
    if wrong or not links or len(links) != len(set(links)):
        raise RuntimeError(f"{len(links)} links exported, wrong matches: {wrong}")
    return {"links": len(links), "matches": len(rows), "seconds": round(seconds, 1)}


CHECKS: dict[str, Callable[[], dict[str, Any]]] = {
    "modules": _modules,
    "qt": _qt,
    "images": _images,
    "https": _https,
    "onnx": _onnx,
    "credentials": _credentials,
    "demo_scan": _demo_scan,
}


def check_bundle(report: Path) -> int:
    results: dict[str, Any] = {}
    for name, check in CHECKS.items():
        try:
            results[name] = {"ok": True, **check()}
        except Exception:
            results[name] = {"ok": False, "error": traceback.format_exc()}
    ok = all(r["ok"] for r in results.values())
    report.write_text(json.dumps({"ok": ok, "checks": results}, indent=2), "utf-8")
    return 0 if ok else 1


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == "--check-bundle":
        return check_bundle(Path(sys.argv[2]))
    from sourcefinder.__main__ import main as run

    return run() or 0


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
