# PyInstaller build description. Run through build.ps1, or: pyinstaller packaging/sourcefinder.spec
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files, collect_submodules

HERE = Path(SPECPATH)
ROOT = HERE.parent
WINDOWS = sys.platform == "win32"

VERSION = re.search(
    r'__version__ = "([^"]+)"', (ROOT / "src/sourcefinder/__init__.py").read_text("utf-8")
).group(1)
NUMBERS = tuple(int(n) for n in re.findall(r"\d+", VERSION)[:4])
NUMBERS += (0,) * (4 - len(NUMBERS))

version_info = None
if WINDOWS:
    from PyInstaller.utils.win32.versioninfo import (
        FixedFileInfo,
        StringFileInfo,
        StringStruct,
        StringTable,
        VarFileInfo,
        VarStruct,
        VSVersionInfo,
    )

    version_info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=NUMBERS, prodvers=NUMBERS),
        kids=[
            StringFileInfo(
                [
                    StringTable(
                        "040904B0",
                        [
                            StringStruct("ProductName", "SourceFinder"),
                            StringStruct("FileDescription", "SourceFinder"),
                            StringStruct("ProductVersion", VERSION),
                            StringStruct("FileVersion", VERSION),
                            StringStruct("OriginalFilename", "SourceFinder.exe"),
                        ],
                    )
                ]
            ),
            VarFileInfo([VarStruct("Translation", [1033, 1200])]),
        ],
    )

datas = collect_data_files("sourcefinder")
# build.ps1 puts both there. Without the model the app works, but finds fewer matches by itself.
datas += [(str(model), "sourcefinder/models") for model in (ROOT / "models").glob("*.onnx")]
datas += [(str(notices), ".") for notices in (ROOT / "build").glob("THIRD_PARTY_NOTICES.txt")]

analysis = Analysis(
    [str(HERE / "launcher.py")],
    pathex=[str(ROOT / "src")],
    datas=datas,
    # Parts of the app are imported only when they are needed.
    hiddenimports=collect_submodules("sourcefinder"),
    # Optional for development. The app works without them, and they add gigabytes.
    excludes=["torch", "torchvision", "open_clip", "tkinter", "matplotlib", "IPython", "pytest"],
)

exe = EXE(
    PYZ(analysis.pure),
    analysis.scripts,
    exclude_binaries=True,
    name="SourceFinder",
    icon=str(ROOT / "src/sourcefinder/ui/app.ico") if WINDOWS else None,
    version=version_info,
    console=False,
    # Compressed executables start more slowly and are often reported by virus scanners.
    upx=False,
)
COLLECT(exe, analysis.binaries, analysis.datas, name="SourceFinder", upx=False)
