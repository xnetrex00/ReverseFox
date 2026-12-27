"""User settings, stored as JSON. Credentials never go in here (see ``credentials.py``)."""

from __future__ import annotations

import dataclasses
import json
import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from platformdirs import user_data_path

log = logging.getLogger(__name__)

APP_NAME = "SourceFinder"


@dataclass(frozen=True, slots=True)
class EbayConfig:
    marketplace: str = "EBAY_DE"
    #: "production" or "sandbox"
    environment: str = "production"
    #: Own cap below eBay's limit, per day. 0 means no own cap.
    daily_request_limit: int = 5000
    requests_per_second: float = 5.0
    #: Read every variation of a listing (one extra call per variation listing).
    expand_variations: bool = True
    concurrency: int = 4


@dataclass(frozen=True, slots=True)
class KeepaConfig:
    #: Amazon.de
    domain: int = 3
    #: Own cap per scan. 0 means no own cap.
    tokens_per_scan_limit: int = 0
    concurrency: int = 4


@dataclass(frozen=True, slots=True)
class VisualConfig:
    """Paid external image search. Off until the user turns it on."""

    enabled: bool = False
    provider: str = "serpapi"
    searches_per_scan_limit: int = 100


@dataclass(frozen=True, slots=True)
class MatchingConfig:
    image_matching_enabled: bool = True
    ocr_enabled: bool = False
    #: "auto", "cuda" or "cpu"
    device: str = "auto"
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
    max_keyword_queries: int = 2
    max_candidates: int = 10
    max_attempts: int = 3
    #: Finished results are reused for this long if the listing is unchanged.
    reuse_match_days: int = 30
    reuse_no_match_days: int = 7


@dataclass(frozen=True, slots=True)
class AppConfig:
    ebay: EbayConfig = field(default_factory=EbayConfig)
    keepa: KeepaConfig = field(default_factory=KeepaConfig)
    visual: VisualConfig = field(default_factory=VisualConfig)
    matching: MatchingConfig = field(default_factory=MatchingConfig)
    engine: EngineConfig = field(default_factory=EngineConfig)
    export_header: bool = False


def data_dir() -> Path:
    """Folder for the database, settings, logs and model files."""
    override = os.environ.get("SOURCEFINDER_DATA_DIR")
    path = Path(override) if override else user_data_path(APP_NAME, appauthor=False)
    path.mkdir(parents=True, exist_ok=True)
    return path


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
    return _build(AppConfig, raw)


def save_config(config: AppConfig, path: Path | None = None) -> None:
    path = path or _config_path()
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(dataclasses.asdict(config), indent=2), "utf-8")
    os.replace(tmp, path)
