"""Official NEMWEB catalog discovery for one delivery-day source horizon."""

from __future__ import annotations

import re
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import date, timedelta
from html.parser import HTMLParser

from nem_curve_explorer.aemo.fetch import USER_AGENT
from nem_curve_explorer.config import AppConfig
from nem_curve_explorer.models import Product, SourceArtifact

P5_MAPPING_TABLES = ("P5MIN_SCENARIODEMAND", "P5MIN_SCENARIODEMANDTRK")
P30_MAPPING_TABLES = (
    "PREDISPATCHSCENARIODEMAND",
    "PREDISPATCHSCENARIODEMANDTRK",
)


class SourceDiscoveryError(RuntimeError):
    """Raised when an expected official table-level artifact is absent."""


@dataclass(frozen=True, slots=True)
class CandidateSourceCoverage:
    delivery_date: date
    source_start: date
    source_end: date
    reason: str


@dataclass(frozen=True, slots=True)
class CatalogResult:
    coverage: CandidateSourceCoverage
    artifacts: tuple[SourceArtifact, ...]
    catalog_urls: tuple[str, ...]


class _LinkParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() != "a":
            return
        href = next((value for name, value in attrs if name.lower() == "href"), None)
        if href:
            self.links.append(href)


def derive_candidate_coverage(delivery_date: date) -> CandidateSourceCoverage:
    """Cover the prior-day P30 horizon through the selected delivery day."""
    return CandidateSourceCoverage(
        delivery_date=delivery_date,
        source_start=delivery_date - timedelta(days=1),
        source_end=delivery_date,
        reason=(
            "P5 sources begin within the final hour; retained P30 publications first contain "
            "targets during the preceding NEM day"
        ),
    )


def _read_links(url: str, config: AppConfig) -> tuple[str, ...]:
    payload: bytes | None = None
    for attempt in range(config.retry_count + 1):
        request = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, "Accept": "text/html"}
        )
        try:
            with urllib.request.urlopen(request, timeout=config.http_timeout_seconds) as response:
                content_type = response.headers.get_content_type().lower()
                if content_type not in {"text/html", "application/xhtml+xml"}:
                    raise SourceDiscoveryError(
                        f"Official catalog {url} returned unexpected content type {content_type!r}"
                    )
                payload = response.read(4 * 1024 * 1024 + 1)
            break
        except (OSError, urllib.error.URLError) as exc:
            transient = 500 <= exc.code < 600 if isinstance(exc, urllib.error.HTTPError) else True
            if attempt >= config.retry_count or not transient:
                raise SourceDiscoveryError(f"Unable to read official catalog {url}: {exc}") from exc
            time.sleep(min(2**attempt, 8))
    if payload is None:
        raise SourceDiscoveryError(f"Official catalog {url} returned no content")
    if len(payload) > 4 * 1024 * 1024:
        raise SourceDiscoveryError(f"Official directory listing is unexpectedly large: {url}")
    parser = _LinkParser()
    try:
        listing = payload.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise SourceDiscoveryError(f"Official catalog {url} contains invalid UTF-8: {exc}") from exc
    parser.feed(listing)
    return tuple(urllib.parse.urljoin(url, link) for link in parser.links)


def _months(start: date, end: date) -> tuple[tuple[int, int], ...]:
    result: list[tuple[int, int]] = []
    current = start.replace(day=1)
    final = end.replace(day=1)
    while current <= final:
        result.append((current.year, current.month))
        current = (current.replace(day=28) + timedelta(days=4)).replace(day=1)
    return tuple(result)


def _validated_catalog_link(url: str, config: AppConfig) -> str:
    parsed = urllib.parse.urlparse(url)
    configured_hosts = {
        urllib.parse.urlparse(config.source_catalog.nemweb_base_url).hostname,
        urllib.parse.urlparse(config.source_catalog.mmsdm_archive_url).hostname,
    }
    if parsed.scheme != "https" or parsed.hostname not in configured_hosts:
        raise SourceDiscoveryError(
            f"Official catalog returned an off-host or non-HTTPS source URL: {url}"
        )
    return url


def _monthly_directory(config: AppConfig, year: int, month: int, subdirectory: str) -> str:
    root = config.source_catalog.mmsdm_archive_url
    return f"{root}{year}/MMSDM_{year}_{month:02d}/MMSDM_Historical_Data_SQLLoader/{subdirectory}/"


def _select_table_link(links: tuple[str, ...], table: str, *, all_data: bool) -> str:
    decoded = tuple((link, urllib.parse.unquote(link).upper()) for link in links)
    marker = f"#{table.upper()}#"
    matches = [
        link
        for link, text in decoded
        if marker in text
        and text.endswith(".ZIP")
        and (("#ALL#" in text) if all_data else ("#ALL#" not in text))
    ]
    if len(matches) != 1:
        raise SourceDiscoveryError(
            f"Expected exactly one official {'all-data ' if all_data else ''}{table} archive; "
            f"found {len(matches)}"
        )
    return matches[0]


_WEEKLY_SENSITIVITY_PATTERN = re.compile(
    r"PUBLIC_PREDISPATCH_SENSITIVITIES_(\d{8})_(\d{8})\.ZIP$", re.IGNORECASE
)


def _select_p30_weekly_links(
    links: tuple[str, ...], coverage: CandidateSourceCoverage
) -> tuple[str, ...]:
    selected: list[str] = []
    for link in links:
        name = urllib.parse.unquote(link).rsplit("/", 1)[-1]
        match = _WEEKLY_SENSITIVITY_PATTERN.fullmatch(name)
        if not match:
            continue
        archive_start = date.fromisoformat(
            f"{match.group(1)[:4]}-{match.group(1)[4:6]}-{match.group(1)[6:]}"
        )
        archive_end = date.fromisoformat(
            f"{match.group(2)[:4]}-{match.group(2)[4:6]}-{match.group(2)[6:]}"
        )
        if archive_start <= coverage.source_end and archive_end >= coverage.source_start:
            selected.append(link)
    if not selected:
        raise SourceDiscoveryError(
            "No retained official P30 sensitivity weekly archive overlaps "
            f"{coverage.source_start} to {coverage.source_end}"
        )
    return tuple(sorted(selected))


def discover_official_artifacts(delivery_date: date, config: AppConfig) -> CatalogResult:
    """Discover only the required official table/member families.

    All-data base tables preserve historical run/case records; ordinary DATA
    table archives provide mapping and P5 sensitivity rows. P30 sensitivities
    come from retained publication archives because their member filenames
    preserve the historical posting timestamp.
    """
    coverage = derive_candidate_coverage(delivery_date)
    artifacts: list[SourceArtifact] = []
    catalog_urls: list[str] = []
    for year, month in _months(coverage.source_start, coverage.source_end):
        data_url = _monthly_directory(config, year, month, "DATA")
        p5_all_url = _monthly_directory(config, year, month, "P5MIN_ALL_DATA")
        p30_all_url = _monthly_directory(config, year, month, "PREDISP_ALL_DATA")
        data_links = _read_links(data_url, config)
        p5_all_links = _read_links(p5_all_url, config)
        p30_all_links = _read_links(p30_all_url, config)
        catalog_urls.extend((data_url, p5_all_url, p30_all_url))
        table_specs = (
            *((table, Product.P5, data_links, False) for table in P5_MAPPING_TABLES),
            *((table, Product.P30, data_links, False) for table in P30_MAPPING_TABLES),
            ("P5MIN_PRICESENSITIVITIES", Product.P5, data_links, False),
            ("P5MIN_REGIONSOLUTION", Product.P5, p5_all_links, True),
            ("PREDISPATCHPRICE", Product.P30, p30_all_links, True),
            ("PREDISPATCHREGIONSUM", Product.P30, p30_all_links, True),
        )
        for table, product, links, all_data in table_specs:
            url = _validated_catalog_link(
                _select_table_link(links, table, all_data=all_data), config
            )
            archive_name = urllib.parse.unquote(url).rsplit("/", 1)[-1]
            local_path = config.raw_cache_path / f"{year}-{month:02d}" / archive_name
            artifacts.append(
                SourceArtifact(
                    url=url,
                    archive_name=archive_name,
                    local_path=local_path,
                    product=product,
                    source_table=table,
                    historical_available_at=None,
                    availability_basis=None,
                )
            )
    p30_catalog = (
        f"{config.source_catalog.nemweb_base_url}/Reports/ARCHIVE/Predispatch_Sensitivities/"
    )
    p30_links = _read_links(p30_catalog, config)
    catalog_urls.append(p30_catalog)
    for url in _select_p30_weekly_links(p30_links, coverage):
        url = _validated_catalog_link(url, config)
        archive_name = urllib.parse.unquote(url).rsplit("/", 1)[-1]
        artifacts.append(
            SourceArtifact(
                url=url,
                archive_name=archive_name,
                local_path=config.raw_cache_path / "predispatch_sensitivities" / archive_name,
                product=Product.P30,
                source_table="PREDISPATCHPRICESENSITIVITIES",
                historical_available_at=None,
                availability_basis=None,
            )
        )
    identities = {(artifact.url, artifact.source_table) for artifact in artifacts}
    if len(identities) != len(artifacts):
        raise SourceDiscoveryError("Official catalog produced duplicate source identities")
    return CatalogResult(
        coverage=coverage,
        artifacts=tuple(
            sorted(artifacts, key=lambda item: (item.product, item.source_table, item.url))
        ),
        catalog_urls=tuple(catalog_urls),
    )
