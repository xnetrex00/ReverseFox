import json
from dataclasses import replace
from pathlib import Path

from sourcefinder.config import AppConfig, load_config, save_config


def test_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    config = AppConfig()
    config = replace(config, export_header=True, engine=replace(config.engine, max_attempts=7))
    save_config(config, path)
    assert load_config(path) == config


def test_missing_and_broken_files_give_defaults(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    assert load_config(path) == AppConfig()
    path.write_text("{ not json", "utf-8")
    assert load_config(path) == AppConfig()


def test_unknown_and_mistyped_values_are_ignored(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"
    raw = {
        "from_a_newer_version": 1,
        "export_header": "yes",
        "engine": {"max_attempts": "many", "max_candidates": 5},
        "matching": {"exact_threshold": 95},
    }
    path.write_text(json.dumps(raw), "utf-8")
    config = load_config(path)
    assert config.export_header is False
    assert config.engine.max_attempts == AppConfig().engine.max_attempts
    assert config.engine.max_candidates == 5
    assert config.matching.exact_threshold == 95.0
