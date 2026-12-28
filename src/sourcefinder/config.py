"""User settings, stored as JSON."""

from __future__ import annotations

import dataclasses
import json
import logging
import os
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

from platformdirs import user_data_path, user_documents_path

from .models import SearchMode

log = logging.getLogger(__name__)

APP_NAME = "SourceFinder"


@dataclass(frozen=True, slots=True)
class SearchConfig:
    #: What the start screen offers first. The mode of a scan is chosen when it starts.
    mode: SearchMode = SearchMode.CASCADE
    #: Read a listing's page for EAN, brand and part number if title and picture do not settle it.
    read_item_pages: bool = True
    #: Look up the picture when codes and keywords led nowhere.
    use_lens: bool = True
    #: Own cap on searches per provider and scan. 0 means no own cap.
    searches_per_scan_limit: int = 0


@dataclass(frozen=True, slots=True)
class BrowserConfig:
    """Shortest time in seconds from one page to the next on the same site.

    A scan starts slower, gets faster while the site answers, and slows down after a block. The
    names differ from those of version 0.1, whose stored values were fixed pauses.
    """

    ebay_pause: float = 3.0
    #: With 1 s, Amazon answered all 8,024 searches of one scan. eBay and Google did not.
    amazon_pause: float = 1.5
    google_pause: float = 10.0
    #: "auto", "edge", "chrome" or "brave". Used from the next scan on.
    program: str = "auto"


@dataclass(frozen=True, slots=True)
class MatchingConfig:
    image_matching_enabled: bool = True
    ocr_enabled: bool = False
    #: "cuda" is any graphics card. Everything else is the CPU, also the "auto" of older versions.
    device: str = "cpu"
    image_batch_size: int = 32
    max_images_per_product: int = 4
    #: Confidence from which a match without conflicts is exported automatically.
    exact_threshold: float = 90.0
    #: Below this a candidate is not worth showing for review.
    review_threshold: float = 55.0


@dataclass(frozen=True, slots=True)
class EngineConfig:
    #: Listings processed at the same time.
    listing_concurrency: int = 48
    #: Parallel downloads of product images.
    network_concurrency: int = 16
    #: Every query loads a page, which takes seconds.
    max_keyword_queries: int = 1
    #: Products to compare per search. A result page of Amazon holds about 50, and all of them are
    #: loaded anyway.
    results_per_search: int = 60
    max_attempts: int = 3
    #: Scanning a store again searches only new and changed listings. Matches of the others are
    #: kept, and those without a match are searched again after this time.
    reuse_no_match_days: int = 30
    #: How long search answers are stored. After a change of the settings they spare the search.
    keep_answers_days: int = 365


@dataclass(frozen=True, slots=True)
class QueueConfig:
    """What the app does by itself while several stores run, for example overnight."""

    #: Write the links of a queue to a CSV file without being asked.
    save_csv: bool = True
    #: Where these files go. Empty means ``default_csv_folder``.
    folder: str = ""
    #: Keep the computer from going to sleep during a scan.
    keep_awake: bool = True


@dataclass(frozen=True, slots=True)
class AppConfig:
    search: SearchConfig = field(default_factory=SearchConfig)
    browser: BrowserConfig = field(default_factory=BrowserConfig)
    matching: MatchingConfig = field(default_factory=MatchingConfig)
    engine: EngineConfig = field(default_factory=EngineConfig)
    queue: QueueConfig = field(default_factory=QueueConfig)
    export_header: bool = False
    #: Leave links out of an export that an earlier scan's export contained.
    export_new_only: bool = True


def data_dir() -> Path:
    """Folder for the database, settings, logs and model files."""
    override = os.environ.get("SOURCEFINDER_DATA_DIR")
    path = Path(override) if override else user_data_path(APP_NAME, appauthor=False)
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_csv_folder() -> Path:
    """Where automatically saved CSV files go. A moved data folder takes them along."""
    if os.environ.get("SOURCEFINDER_DATA_DIR"):
        return data_dir() / "csv"
    return user_documents_path() / APP_NAME


def _config_path() -> Path:
    return data_dir() / "settings.json"


def _build[T](cls: type[T], raw: Any) -> T:
    """Read known fields of the right type; anything else keeps its default."""
    defaults = cls()
    if not isinstance(raw, dict):
        return defaults
    values: dict[str, Any] = {}
    for f in dataclasses.fields(cls):  # type: ignore[arg-type]
        if f.name not in raw:
            continue
        value, default = raw[f.name], getattr(defaults, f.name)
        if dataclasses.is_dataclass(default):
            values[f.name] = _build(type(default), value)
        elif isinstance(default, StrEnum):
            if value in list(type(default)):
                values[f.name] = type(default)(value)
        elif isinstance(default, bool) or isinstance(value, bool):
            if isinstance(value, bool) and isinstance(default, bool):
                values[f.name] = value
        elif isinstance(default, float) and isinstance(value, int | float):
            values[f.name] = float(value)
        elif isinstance(value, type(default)):
            values[f.name] = value
    return cls(**values)


def load_config(path: Path | None = None) -> AppConfig:
    path = path or _config_path()
    try:
        raw = json.loads(path.read_text("utf-8"))
    except FileNotFoundError:
        return AppConfig()
    except (OSError, ValueError) as exc:
        log.warning("Settings file is unreadable, using defaults: %s", exc)
        return AppConfig()
    return _build(AppConfig, _chosen(raw))


#: Marks a file that holds only what differs from the defaults.
_FORMAT = 2
#: The shortest pauses of version 0.3, which led to many blocks. It stored them with every save.
_OLD_PAUSES = {"ebay_pause": 1.0, "amazon_pause": 1.0, "google_pause": 5.0}
#: The shortest pause for Amazon in versions 0.4 and 0.5, stored in the same way.
_OLD_AMAZON_PAUSE = 3.0
#: All of the engine's values that the settings dialog shows.
_ENGINE_SETTINGS = ("reuse_no_match_days",)


def _chosen(raw: Any) -> Any:
    """What the user has chosen, without the defaults of an earlier version.

    Up to version 0.5 every value was stored with every save, also those that no setting shows.
    Kept, they would hold back the better defaults of a later version: files from before 0.5
    compare only ten products per search, for example.
    """
    if not isinstance(raw, dict) or raw.get("format") == _FORMAT:
        return raw
    chosen = dict(raw)
    if isinstance(engine := chosen.get("engine"), dict):
        chosen["engine"] = {name: engine[name] for name in _ENGINE_SETTINGS if name in engine}
    if isinstance(matching := chosen.get("matching"), dict):
        chosen["matching"] = {n: v for n, v in matching.items() if n != "review_threshold"}
    if chosen.get("browser") == _OLD_PAUSES:  # without ``program``, so from that version
        del chosen["browser"]
    elif isinstance(browser := chosen.get("browser"), dict):
        chosen["browser"] = {
            n: v for n, v in browser.items() if (n, v) != ("amazon_pause", _OLD_AMAZON_PAUSE)
        }
    return chosen


def _differences(config: Any, defaults: Any) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for f in dataclasses.fields(config):
        value, default = getattr(config, f.name), getattr(defaults, f.name)
        if dataclasses.is_dataclass(value):
            if inner := _differences(value, default):
                found[f.name] = inner
        elif value != default:
            found[f.name] = value
    return found


def save_config(config: AppConfig, path: Path | None = None) -> None:
    """Store only what differs from the defaults, so that an update can bring better ones."""
    path = path or _config_path()
    tmp = path.with_suffix(".tmp")
    values = {"format": _FORMAT, **_differences(config, AppConfig())}
    tmp.write_text(json.dumps(values, indent=2), "utf-8")
    os.replace(tmp, path)
