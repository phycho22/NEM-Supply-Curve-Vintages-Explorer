"""Application configuration and the fixed NEM market-time model."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from typing import Final

CONFIG_ENV_VAR: Final = "NEM_CURVE_EXPLORER_CONFIG"
NEM_TIMEZONE: Final = timezone(timedelta(hours=10), name="AEST")
NEM_TIMEZONE_LABEL: Final = "NEM time (fixed AEST / UTC+10)"


@dataclass(frozen=True, slots=True)
class RegionOption:
    """One supported NEM region and its launcher-facing state label."""

    region_id: str
    display_name: str


SUPPORTED_REGIONS: Final[tuple[RegionOption, ...]] = (
    RegionOption("NSW1", "New South Wales (includes ACT)"),
    RegionOption("QLD1", "Queensland"),
    RegionOption("VIC1", "Victoria"),
    RegionOption("SA1", "South Australia"),
    RegionOption("TAS1", "Tasmania"),
)
SUPPORTED_REGION_IDS: Final[tuple[str, ...]] = tuple(
    option.region_id for option in SUPPORTED_REGIONS
)


class ConfigurationError(ValueError):
    """Raised when configuration is missing or internally inconsistent."""


@dataclass(frozen=True, slots=True)
class SourceCatalogConfig:
    nemweb_base_url: str
    mmsdm_archive_url: str


@dataclass(frozen=True, slots=True)
class AppConfig:
    config_path: Path
    region_id: str
    default_delivery_date: date
    data_dir: Path
    database_path: Path
    raw_cache_path: Path
    manifest_path: Path
    log_path: Path
    source_catalog: SourceCatalogConfig
    http_timeout_seconds: int
    retry_count: int
    download_chunk_size: int

    def with_region(self, region_id: str) -> AppConfig:
        """Return an otherwise identical configuration for one NEM region."""
        return replace(self, region_id=validate_region_id(region_id))


def validate_region_id(region_id: str) -> str:
    """Return a canonical supported NEM region ID or raise a clear error."""
    candidate = region_id.strip().upper()
    if candidate not in SUPPORTED_REGION_IDS:
        supported = ", ".join(SUPPORTED_REGION_IDS)
        raise ConfigurationError(
            f"Unsupported region_id {region_id!r}; expected one of: {supported}. "
            "ACT is represented by NSW1."
        )
    return candidate


def default_config_path() -> Path:
    """Return the explicit environment override or repository configuration."""
    configured = os.environ.get(CONFIG_ENV_VAR)
    if configured:
        return Path(configured).expanduser().resolve()
    source_checkout = Path(__file__).resolve().parents[2] / "config.json"
    if source_checkout.is_file():
        return source_checkout
    current_directory = Path.cwd() / "config.json"
    if current_directory.is_file():
        return current_directory.resolve()
    raise ConfigurationError(f"No config.json found; set {CONFIG_ENV_VAR} or pass --config PATH")


def _resolve_from(base: Path, value: object, field: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ConfigurationError(f"{field} must be a non-empty path string")
    candidate = Path(value).expanduser()
    return (base / candidate).resolve() if not candidate.is_absolute() else candidate.resolve()


def load_config(path: str | Path | None = None) -> AppConfig:
    """Load configuration, resolving every runtime path beside the config file."""
    config_path = Path(path).expanduser().resolve() if path else default_config_path()
    try:
        payload = json.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ConfigurationError(f"Configuration file does not exist: {config_path}") from exc
    except json.JSONDecodeError as exc:
        raise ConfigurationError(f"Invalid JSON in {config_path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ConfigurationError("Configuration root must be a JSON object")

    base = config_path.parent
    data_dir = _resolve_from(base, payload.get("data_dir"), "data_dir")
    source_payload = payload.get("source_catalog")
    if not isinstance(source_payload, dict):
        raise ConfigurationError("source_catalog must be a JSON object")
    try:
        delivery_date = date.fromisoformat(str(payload["default_delivery_date"]))
        region_id = validate_region_id(str(payload["region_id"]))
        timeout = int(payload["http_timeout_seconds"])
        retries = int(payload["retry_count"])
        chunk_size = int(payload["download_chunk_size"])
        source_catalog = SourceCatalogConfig(
            nemweb_base_url=str(source_payload["nemweb_base_url"]).rstrip("/"),
            mmsdm_archive_url=str(source_payload["mmsdm_archive_url"]).rstrip("/") + "/",
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise ConfigurationError(f"Missing or invalid configuration setting: {exc}") from exc
    if timeout <= 0 or retries < 0 or chunk_size <= 0:
        raise ConfigurationError(
            "HTTP timeout/chunk size must be positive and retry_count non-negative"
        )

    def data_path(field: str) -> Path:
        value = payload.get(field)
        if not isinstance(value, str) or not value.strip():
            raise ConfigurationError(f"{field} must be a non-empty path string")
        candidate = Path(value).expanduser()
        return candidate.resolve() if candidate.is_absolute() else (data_dir / candidate).resolve()

    return AppConfig(
        config_path=config_path,
        region_id=region_id,
        default_delivery_date=delivery_date,
        data_dir=data_dir,
        database_path=data_path("database_path"),
        raw_cache_path=data_path("raw_cache_path"),
        manifest_path=data_path("manifest_path"),
        log_path=data_path("log_path"),
        source_catalog=source_catalog,
        http_timeout_seconds=timeout,
        retry_count=retries,
        download_chunk_size=chunk_size,
    )


def nem_datetime(day: date, value: time = time.min) -> datetime:
    """Combine a calendar date and wall time on the fixed NEM clock."""
    return datetime.combine(day, value, tzinfo=NEM_TIMEZONE)


def parse_nem_datetime(value: str) -> datetime:
    """Parse user/source text and normalise it to fixed AEST.

    Naive values are explicitly interpreted as NEM wall time, never as the
    operating system's local timezone.
    """
    candidate = value.strip().replace(" AEST", "+10:00")
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError as exc:
        raise ValueError(f"Invalid NEM datetime {value!r}") from exc
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=NEM_TIMEZONE)
    return parsed.astimezone(NEM_TIMEZONE)


def ensure_nem_datetime(value: datetime, *, name: str = "datetime") -> datetime:
    """Require an aware timestamp and normalise it to the NEM fixed offset."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware NEM time")
    return value.astimezone(NEM_TIMEZONE)


def to_nem_iso(value: datetime) -> str:
    """Return a seconds-precision ISO-8601 timestamp with the +10:00 offset."""
    return ensure_nem_datetime(value).isoformat(timespec="seconds")


def parse_delivery_date(value: str | date) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"Invalid delivery date {value!r}; expected YYYY-MM-DD") from exc


def delivery_targets(delivery_date: date) -> tuple[datetime, ...]:
    """Return the 288 five-minute interval endings for a NEM delivery day."""
    start = nem_datetime(delivery_date)
    return tuple(start + timedelta(minutes=5 * index) for index in range(1, 289))


def is_native_p30_target(target: datetime) -> bool:
    target = ensure_nem_datetime(target, name="target")
    return target.second == 0 and target.microsecond == 0 and target.minute in (0, 30)


def target_label(target: datetime, delivery_date: date) -> str:
    target = ensure_nem_datetime(target, name="target")
    if target.date() != delivery_date:
        return f"{target:%Y-%m-%d} 00:00 (final interval)"
    return target.strftime("%H:%M")
