import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import pytest

from sourcefinder.app import create_controller
from sourcefinder.config import AppConfig
from sourcefinder.engine import Controller


@pytest.fixture
def config() -> AppConfig:
    return AppConfig()


@pytest.fixture
def controller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, config: AppConfig
) -> Iterator[Controller]:
    monkeypatch.setenv("SOURCEFINDER_DATA_DIR", str(tmp_path / "data"))
    controller = create_controller(replace(config))
    yield controller
    controller.shutdown()
