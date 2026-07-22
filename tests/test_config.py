"""Configuration-path tests for the self-contained repository layout."""

from __future__ import annotations

import json
from dataclasses import FrozenInstanceError
from pathlib import Path

import pytest

from nem_curve_explorer.config import (
    SUPPORTED_REGION_IDS,
    SUPPORTED_REGIONS,
    ConfigurationError,
    load_config,
    validate_region_id,
)


def test_checked_in_config_keeps_runtime_data_below_repository() -> None:
    repository_root = Path(__file__).resolve().parents[1]
    config_path = repository_root / "config.json"
    payload = json.loads(config_path.read_text(encoding="utf-8"))

    assert payload["data_dir"] == "./data"

    config = load_config(config_path)
    data_dir = (repository_root / "data").resolve()
    assert config.data_dir == data_dir
    assert config.raw_cache_path == data_dir / "raw"
    assert config.manifest_path == data_dir / "manifests"
    assert config.database_path == data_dir / "processed" / "nem_curve_explorer.sqlite3"
    assert config.log_path == data_dir / "logs"


def test_supported_nem_regions_have_stable_state_labels() -> None:
    assert SUPPORTED_REGION_IDS == ("NSW1", "QLD1", "VIC1", "SA1", "TAS1")
    assert tuple((item.region_id, item.display_name) for item in SUPPORTED_REGIONS) == (
        ("NSW1", "New South Wales (includes ACT)"),
        ("QLD1", "Queensland"),
        ("VIC1", "Victoria"),
        ("SA1", "South Australia"),
        ("TAS1", "Tasmania"),
    )
    with pytest.raises(FrozenInstanceError):
        SUPPORTED_REGIONS[0].display_name = "changed"  # type: ignore[misc]


def test_region_validation_and_immutable_config_override() -> None:
    config = load_config()
    victoria = config.with_region(" vic1 ")

    assert config.region_id == "NSW1"
    assert victoria.region_id == "VIC1"
    assert victoria.database_path == config.database_path
    assert validate_region_id("qld1") == "QLD1"
    with pytest.raises(ConfigurationError, match="ACT is represented by NSW1"):
        validate_region_id("ACT1")


def test_config_accepts_each_supported_region_and_rejects_unknown(
    tmp_path: Path,
) -> None:
    source = json.loads((Path(__file__).resolve().parents[1] / "config.json").read_text())
    source["data_dir"] = "./data"
    for region_id in SUPPORTED_REGION_IDS:
        source["region_id"] = region_id
        path = tmp_path / f"{region_id}.json"
        path.write_text(json.dumps(source), encoding="utf-8")
        assert load_config(path).region_id == region_id

    source["region_id"] = "WA1"
    invalid_path = tmp_path / "invalid.json"
    invalid_path.write_text(json.dumps(source), encoding="utf-8")
    with pytest.raises(ConfigurationError, match="Unsupported region_id"):
        load_config(invalid_path)
