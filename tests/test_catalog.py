"""Offline catalog-discovery tests using retained-style directory listings."""

from __future__ import annotations

import io
import urllib.error
from datetime import date
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from nem_curve_explorer.aemo import catalog
from nem_curve_explorer.aemo.catalog import (
    SourceDiscoveryError,
    derive_candidate_coverage,
    discover_official_artifacts,
)
from nem_curve_explorer.config import AppConfig, SourceCatalogConfig
from nem_curve_explorer.models import Product


class FakeHtmlResponse(io.BytesIO):
    def __init__(self, payload: bytes, *, content_type: str = "text/html") -> None:
        super().__init__(payload)
        headers = Message()
        headers["Content-Type"] = content_type
        self.headers = headers


def config_for(tmp_path: Path, *, retries: int = 0) -> AppConfig:
    data_dir = tmp_path / "data"
    return AppConfig(
        config_path=tmp_path / "config.json",
        region_id="NSW1",
        default_delivery_date=date(2026, 1, 10),
        data_dir=data_dir,
        database_path=data_dir / "processed" / "curves.sqlite3",
        raw_cache_path=data_dir / "raw",
        manifest_path=data_dir / "manifests",
        log_path=data_dir / "logs",
        source_catalog=SourceCatalogConfig(
            nemweb_base_url="https://nemweb.example.invalid",
            mmsdm_archive_url="https://nemweb.example.invalid/Data_Archive/Wholesale/",
        ),
        http_timeout_seconds=13,
        retry_count=retries,
        download_chunk_size=1024,
    )


def encoded_table_link(table: str, *, all_data: bool = False) -> str:
    all_marker = "%23ALL" if all_data else ""
    return f"PUBLIC%23{table}%23JANUARY{all_marker}%23SOURCE.ZIP"


def test_candidate_coverage_automatically_includes_prior_nem_day() -> None:
    coverage = derive_candidate_coverage(date(2026, 1, 10))

    assert coverage.delivery_date == date(2026, 1, 10)
    assert coverage.source_start == date(2026, 1, 9)
    assert coverage.source_end == date(2026, 1, 10)
    assert "preceding NEM day" in coverage.reason


def test_month_enumeration_includes_both_sides_of_year_boundary() -> None:
    assert catalog._months(date(2025, 12, 31), date(2026, 1, 2)) == (
        (2025, 12),
        (2026, 1),
    )


def test_directory_listing_is_read_with_timeout_user_agent_and_relative_link_resolution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = config_for(tmp_path)
    calls: list[tuple[Any, int]] = []
    payload = (
        b'<html><a href="PUBLIC%23TABLE%23SOURCE.ZIP">source</a>'
        b'<a href="../parent.zip">parent</a></html>'
    )

    def fake_urlopen(request: Any, *, timeout: int):
        calls.append((request, timeout))
        return FakeHtmlResponse(payload)

    monkeypatch.setattr(catalog.urllib.request, "urlopen", fake_urlopen)

    links = catalog._read_links("https://nemweb.example.invalid/directory/", config)

    assert links == (
        "https://nemweb.example.invalid/directory/PUBLIC%23TABLE%23SOURCE.ZIP",
        "https://nemweb.example.invalid/parent.zip",
    )
    assert len(calls) == 1
    request, timeout = calls[0]
    assert timeout == 13
    assert request.get_header("User-agent") == catalog.USER_AGENT
    assert request.get_header("Accept") == "text/html"


@pytest.mark.parametrize(
    ("payload", "content_type", "message"),
    [
        (b"{}", "application/json", "unexpected content type"),
        (b"\xff\xfe", "text/html", "invalid UTF-8"),
        (b"x" * (4 * 1024 * 1024 + 1), "text/html", "unexpectedly large"),
    ],
    ids=("wrong-content-type", "invalid-utf8", "oversized-listing"),
)
def test_invalid_catalog_response_is_reported_as_discovery_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    payload: bytes,
    content_type: str,
    message: str,
) -> None:
    config = config_for(tmp_path)
    monkeypatch.setattr(
        catalog.urllib.request,
        "urlopen",
        lambda *args, **kwargs: FakeHtmlResponse(payload, content_type=content_type),
    )

    with pytest.raises(SourceDiscoveryError, match=message):
        catalog._read_links("https://nemweb.example.invalid/directory/", config)


def test_catalog_network_failure_preserves_url_and_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = config_for(tmp_path)

    def failed_urlopen(*args: object, **kwargs: object) -> None:
        raise urllib.error.URLError("offline fixture")

    monkeypatch.setattr(catalog.urllib.request, "urlopen", failed_urlopen)

    with pytest.raises(
        SourceDiscoveryError, match=r"Unable to read official catalog.*offline fixture"
    ):
        catalog._read_links("https://nemweb.example.invalid/directory/", config)


def test_catalog_transient_failure_retries_with_bounded_backoff(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = config_for(tmp_path, retries=2)
    attempts = 0
    delays: list[int] = []

    def flaky_urlopen(*args: object, **kwargs: object) -> FakeHtmlResponse:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise urllib.error.URLError("temporary catalog failure")
        return FakeHtmlResponse(b"<html></html>")

    monkeypatch.setattr(catalog.urllib.request, "urlopen", flaky_urlopen)
    monkeypatch.setattr(catalog.time, "sleep", delays.append)

    assert catalog._read_links("https://nemweb.example.invalid/directory/", config) == ()
    assert attempts == 2
    assert delays == [1]


def test_table_archive_selection_is_exact_unique_and_all_data_aware() -> None:
    links = (
        "https://nemweb.example.invalid/PUBLIC%23P5MIN_REGIONSOLUTION%23JAN%23SOURCE.ZIP",
        "https://nemweb.example.invalid/PUBLIC%23P5MIN_REGIONSOLUTION%23JAN%23ALL%23SOURCE.ZIP",
        "https://nemweb.example.invalid/PUBLIC%23OTHER_TABLE%23JAN%23SOURCE.ZIP",
    )

    ordinary = catalog._select_table_link(links, "P5MIN_REGIONSOLUTION", all_data=False)
    all_data = catalog._select_table_link(links, "P5MIN_REGIONSOLUTION", all_data=True)

    assert "%23ALL%23" not in ordinary
    assert "%23ALL%23" in all_data


def test_missing_or_ambiguous_table_archive_is_rejected() -> None:
    duplicate_links = (
        "https://nemweb.example.invalid/A%23P5MIN_REGIONSOLUTION%23SOURCE.ZIP",
        "https://nemweb.example.invalid/B%23P5MIN_REGIONSOLUTION%23SOURCE.ZIP",
    )

    with pytest.raises(SourceDiscoveryError, match="found 0"):
        catalog._select_table_link(tuple(), "P5MIN_REGIONSOLUTION", all_data=False)
    with pytest.raises(SourceDiscoveryError, match="found 2"):
        catalog._select_table_link(duplicate_links, "P5MIN_REGIONSOLUTION", all_data=False)


def test_weekly_p30_selection_uses_inclusive_coverage_overlap_and_stable_order() -> None:
    coverage = derive_candidate_coverage(date(2026, 1, 10))
    links = (
        "https://nemweb.example.invalid/PUBLIC_PREDISPATCH_SENSITIVITIES_20260111_20260117.ZIP",
        "https://nemweb.example.invalid/PUBLIC_PREDISPATCH_SENSITIVITIES_20260110_20260110.ZIP",
        "https://nemweb.example.invalid/PUBLIC_PREDISPATCH_SENSITIVITIES_20260101_20260109.ZIP",
        "https://nemweb.example.invalid/readme.txt",
    )

    selected = catalog._select_p30_weekly_links(links, coverage)

    assert selected == tuple(sorted((links[1], links[2])))


def test_absent_weekly_p30_source_is_an_explicit_failure() -> None:
    coverage = derive_candidate_coverage(date(2026, 1, 10))

    with pytest.raises(SourceDiscoveryError, match="No retained official P30"):
        catalog._select_p30_weekly_links(
            (
                "https://nemweb.example.invalid/"
                "PUBLIC_PREDISPATCH_SENSITIVITIES_20260201_20260207.ZIP",
            ),
            coverage,
        )


def test_full_discovery_returns_only_required_table_level_artifacts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = config_for(tmp_path)
    data_tables = (
        "P5MIN_SCENARIODEMAND",
        "P5MIN_SCENARIODEMANDTRK",
        "PREDISPATCHSCENARIODEMAND",
        "PREDISPATCHSCENARIODEMANDTRK",
        "P5MIN_PRICESENSITIVITIES",
    )
    p5_all_tables = ("P5MIN_REGIONSOLUTION",)
    p30_all_tables = ("PREDISPATCHPRICE", "PREDISPATCHREGIONSUM")
    monthly_root = (
        "https://nemweb.example.invalid/Data_Archive/Wholesale/2026/MMSDM_2026_01/"
        "MMSDM_Historical_Data_SQLLoader/"
    )
    listing_by_url = {
        monthly_root + "DATA/": tuple(encoded_table_link(table) for table in data_tables),
        monthly_root + "P5MIN_ALL_DATA/": tuple(
            encoded_table_link(table, all_data=True) for table in p5_all_tables
        ),
        monthly_root + "PREDISP_ALL_DATA/": tuple(
            encoded_table_link(table, all_data=True) for table in p30_all_tables
        ),
        "https://nemweb.example.invalid/Reports/ARCHIVE/Predispatch_Sensitivities/": (
            "PUBLIC_PREDISPATCH_SENSITIVITIES_20260104_20260110.ZIP",
        ),
    }
    calls: list[str] = []

    def fake_read_links(url: str, received_config: AppConfig) -> tuple[str, ...]:
        assert received_config is config
        calls.append(url)
        return tuple(f"{url}{link}" for link in listing_by_url[url])

    monkeypatch.setattr(catalog, "_read_links", fake_read_links)

    result = discover_official_artifacts(date(2026, 1, 10), config)

    assert result.coverage.source_start == date(2026, 1, 9)
    assert result.coverage.source_end == date(2026, 1, 10)
    assert len(result.artifacts) == 9
    assert len(result.catalog_urls) == 4
    assert calls == list(result.catalog_urls)
    assert {item.source_table for item in result.artifacts} == {
        *data_tables,
        *p5_all_tables,
        *p30_all_tables,
        "PREDISPATCHPRICESENSITIVITIES",
    }
    assert sum(item.product is Product.P5 for item in result.artifacts) == 4
    assert sum(item.product is Product.P30 for item in result.artifacts) == 5
    assert all(config.raw_cache_path in item.local_path.parents for item in result.artifacts)
    assert all("MMSDM_2026_01.zip" not in item.url for item in result.artifacts)
    assert result.artifacts == tuple(
        sorted(result.artifacts, key=lambda item: (item.product, item.source_table, item.url))
    )
