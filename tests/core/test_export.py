import csv
from pathlib import Path

import pytest

from sourcefinder.export import write_links
from sourcefinder.models import ExportFormat

A, B = "B08N5WRWNW", "B07PGL2ZSL"


def test_csv_default_is_one_column_without_header(tmp_path: Path) -> None:
    path = tmp_path / "links.csv"
    assert write_links(path, [A, B]) == [A, B]
    assert path.read_bytes() == (
        b"https://www.amazon.de/dp/B08N5WRWNW\nhttps://www.amazon.de/dp/B07PGL2ZSL\n"
    )
    with path.open(encoding="utf-8", newline="") as file:
        assert [len(row) for row in csv.reader(file)] == [1, 1]


def test_csv_header_is_optional(tmp_path: Path) -> None:
    path = tmp_path / "links.csv"
    write_links(path, [A], header=True)
    assert path.read_text("utf-8").splitlines() == [
        "amazon_url",
        "https://www.amazon.de/dp/B08N5WRWNW",
    ]


@pytest.mark.parametrize(
    ("fmt", "line"),
    [(ExportFormat.TXT, f"https://www.amazon.de/dp/{A}"), (ExportFormat.ASIN, A)],
)
def test_plain_formats_never_get_a_header(tmp_path: Path, fmt: ExportFormat, line: str) -> None:
    path = tmp_path / "links.txt"
    write_links(path, [A], fmt, header=True)
    assert path.read_text("utf-8") == line + "\n"


def test_duplicates_and_invalid_asins_are_left_out(tmp_path: Path) -> None:
    path = tmp_path / "links.csv"
    assert write_links(path, [A, "nonsense", A.lower(), "", B, A]) == [A, B]
    assert len(path.read_text("utf-8").splitlines()) == 2


def test_empty_export_is_an_empty_file(tmp_path: Path) -> None:
    path = tmp_path / "links.csv"
    assert write_links(path, []) == []
    assert path.read_bytes() == b""


def test_failed_export_keeps_the_old_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "links.csv"
    path.write_text("old", "utf-8")

    def full_disk(_: int) -> None:
        raise OSError("No space left on device")

    monkeypatch.setattr("sourcefinder.export.writer.os.fsync", full_disk)
    with pytest.raises(OSError, match="No space"):
        write_links(path, [A])
    assert path.read_text("utf-8") == "old"
    assert [p.name for p in tmp_path.iterdir()] == ["links.csv"]
