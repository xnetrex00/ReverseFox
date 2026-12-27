"""Build step: collect the licences of everything that the packaged app contains.

python packaging/notices.py build/THIRD_PARTY_NOTICES.txt
"""

from __future__ import annotations

import sys
from importlib.metadata import Distribution, PackageNotFoundError, distribution
from pathlib import Path

from packaging.requirements import Requirement

LICENSE_NAMES = ("LICENSE", "LICENCE", "LICENSEREF", "COPYING", "NOTICE", "THIRDPARTY")

MODEL = """\
Image model: OpenCLIP ViT-B-32-quickgelu, trained on LAION-400M (converted to ONNX)
https://github.com/mlfoundations/open_clip
Licence: MIT

Copyright (c) 2012-2021 Gabriel Ilharco, Mitchell Wortsman,
Nicholas Carlini, Rohan Taori, Achal Dave, Vaishaal Shankar,
John Miller, Hongseok Namkoong, Hannaneh Hajishirzi, Ali Farhadi,
Ludwig Schmidt

Permission is hereby granted, free of charge, to any person obtaining
a copy of this software and associated documentation files (the
"Software"), to deal in the Software without restriction, including
without limitation the rights to use, copy, modify, merge, publish,
distribute, sublicense, and/or sell copies of the Software, and to
permit persons to whom the Software is furnished to do so, subject to
the following conditions:

The above copyright notice and this permission notice shall be
included in all copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF
MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE
LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION
OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION
WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
"""


def runtime(root: str, extras: frozenset[str]) -> dict[str, Distribution]:
    """The installed distributions that ``root`` needs to run, without the root itself."""
    found: dict[str, Distribution] = {}
    todo = [(root, extras)]
    seen: set[tuple[str, frozenset[str]]] = set()
    while todo:
        name, wanted = todo.pop()
        if (name, wanted) in seen:
            continue
        seen.add((name, wanted))
        try:
            dist = distribution(name)
        except PackageNotFoundError:
            sys.exit(f"{name} is required but not installed")
        if name != root:
            found[dist.metadata["Name"].lower()] = dist
        for line in dist.requires or ():
            need = Requirement(line)
            environments = [{"extra": extra} for extra in wanted or {""}]
            if need.marker is None or any(need.marker.evaluate(env) for env in environments):
                todo.append((need.name, frozenset(need.extras)))
    return found


def notice(dist: Distribution) -> str:
    meta = dist.metadata
    licence = meta.get("License-Expression") or (meta.get("License") or "").strip().split("\n")[0]
    if not licence:
        kinds = [c for c in meta.get_all("Classifier") or () if c.startswith("License ::")]
        licence = ", ".join(c.rsplit(" :: ", 1)[-1] for c in kinds)
    links = [meta.get("Home-page") or "", *(meta.get_all("Project-URL") or ())]
    homepage = next((link.split(", ")[-1] for link in links if link), "")
    texts = [
        Path(str(file.locate())).read_text("utf-8", errors="replace").strip()
        for file in dist.files or ()
        if file.name.upper().startswith(LICENSE_NAMES)
        and Path(file.name).suffix.lower() not in (".py", ".pyc", ".pyi")
    ]
    head = f"{meta['Name']} {dist.version}\n{homepage}\nLicence: {licence or 'see below'}"
    return "\n\n".join([head, *texts])


def main() -> None:
    target = Path(sys.argv[1])
    dists = runtime("sourcefinder", frozenset({"onnx"}))
    parts = [f"Python {sys.version.split()[0]}\nhttps://www.python.org\nLicence: PSF-2.0", MODEL]
    parts += [notice(dist) for _, dist in sorted(dists.items())]
    target.parent.mkdir(parents=True, exist_ok=True)
    line = "\n\n" + "=" * 80 + "\n\n"
    text = "SourceFinder contains the following third-party software." + line + line.join(parts)
    target.write_text(text + "\n", "utf-8")
    print(f"{target}: {len(dists)} libraries")


if __name__ == "__main__":
    main()
