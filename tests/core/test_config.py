import json
from dataclasses import replace
from pathlib import Path

from sourcefinder.config import AppConfig, BrowserConfig, load_config, save_config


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
        "engine": {"max_attempts": "many", "results_per_search": 5},
        "matching": {"exact_threshold": 95},
    }
    path.write_text(json.dumps(raw), "utf-8")
    config = load_config(path)
    assert config.export_header is False
    assert config.engine.max_attempts == AppConfig().engine.max_attempts
    assert config.engine.results_per_search == 5
    assert config.matching.exact_threshold == 95.0


def test_old_default_pauses_make_way_for_the_new_ones(tmp_path: Path) -> None:
    path = tmp_path / "settings.json"

    def loaded(**browser: object) -> BrowserConfig:
        path.write_text(json.dumps({"browser": browser, "export_header": True}), "utf-8")
        config = load_config(path)
        assert config.export_header
        return config.browser

    old = {"ebay_pause": 1.0, "amazon_pause": 1.0, "google_pause": 5.0}
    assert loaded(**old) == BrowserConfig()
    # What the user has chosen stays, before and after the update.
    assert loaded(**{**old, "amazon_pause": 2.0}).ebay_pause == 1.0
    assert loaded(**old, program="brave").google_pause == 5.0
