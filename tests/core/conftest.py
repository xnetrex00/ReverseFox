from collections.abc import Iterator
from pathlib import Path

import pytest

from sourcefinder.db import Store


@pytest.fixture
def store(tmp_path: Path) -> Iterator[Store]:
    store = Store(tmp_path / "test.db")
    yield store
    store.close()
