"""Staged, idempotent construction of one regional delivery-day database."""

from __future__ import annotations

import hashlib
import json
import logging
import shutil
import urllib.parse
from collections import defaultdict
from collections.abc import Callable
from dataclasses import asdict, replace
from datetime import date, datetime
from pathlib import Path

from nem_curve_explorer import __version__
from nem_curve_explorer.aemo.catalog import (
    CandidateSourceCoverage,
    CatalogResult,
    SourceDiscoveryError,
    derive_candidate_coverage,
    discover_official_artifacts,
)
from nem_curve_explorer.aemo.fetch import (
    DownloadError,
    download_artifact,
    probe_content_length,
)
from nem_curve_explorer.aemo.parse import PARSER_VERSION
from nem_curve_explorer.aemo.scenario_map import (
    ScenarioMappingError,
    select_effective_offsets,
)
from nem_curve_explorer.config import (
    NEM_TIMEZONE,
    NEM_TIMEZONE_LABEL,
    AppConfig,
    delivery_targets,
    load_config,
    parse_delivery_date,
)
from nem_curve_explorer.curves.composite import (
    COMPOSITE_METHOD_VERSION,
    calculate_composite,
)
from nem_curve_explorer.curves.native import (
    EXPECTED_SCENARIO_COUNTS,
    BaseRegionalRecord,
    SensitivityPriceRecord,
    construct_native_curve,
)
from nem_curve_explorer.models import (
    AvailabilityBasis,
    BuildResult,
    BuildStatus,
    BuildWarning,
    CurveQualityStatus,
    FusionStatus,
    NativeCurve,
    Product,
    ScenarioOffset,
    SourceArtifact,
    SourceMember,
)
from nem_curve_explorer.pipeline.asof_state import (
    VintageAvailability,
    build_asof_references,
)
from nem_curve_explorer.pipeline.audit import run_delivery_day_audit
from nem_curve_explorer.pipeline.canonicalize import (
    CanonicalArtifactScan,
    CanonicalRegionalBase,
    CanonicalSensitivity,
    PartialP30Base,
    RawScenarioComponent,
    RawScenarioTracking,
    SourcePointer,
    p30_member_publication,
    scan_artifact,
)
from nem_curve_explorer.storage.sqlite_store import (
    SCHEMA_VERSION,
    AsofStateWrite,
    DerivedCurveWrite,
    SQLiteStore,
)

LOGGER = logging.getLogger(__name__)
MANIFEST_SCHEMA_VERSION = "1"
MINIMUM_WORKING_RESERVE_BYTES = 64 * 1024 * 1024


class BuildPipelineError(RuntimeError):
    """Raised when retained official records cannot be joined unambiguously."""


def _manifest_stem(delivery_date: date, region_id: str) -> str:
    """Keep the established NSW name while isolating every other region."""
    day = delivery_date.isoformat()
    return day if region_id == "NSW1" else f"{day}.{region_id}"


ProgressCallback = Callable[[str], None]
CatalogCallable = Callable[[date, AppConfig], CatalogResult]
DownloadCallable = Callable[..., object]
ScanCallable = Callable[..., CanonicalArtifactScan]


def _now() -> datetime:
    return datetime.now(tz=NEM_TIMEZONE)


def _json_value(value: object) -> object:
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    if hasattr(value, "value"):
        return value.value
    if isinstance(value, tuple):
        return [_json_value(item) for item in value]
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    return value


def _write_json_atomic(path: Path, payload: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_text(
        json.dumps(_json_value(payload), indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    part.replace(path)


def _artifact_manifest(artifact: object) -> dict[str, object]:
    values = asdict(artifact)
    return {key: _json_value(value) for key, value in values.items()}


def _optional_manifest_datetime(value: object, *, field: str) -> datetime | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise BuildPipelineError(f"retained manifest {field} must be an ISO-8601 string or null")
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise BuildPipelineError(
            f"retained manifest {field} is not a valid ISO-8601 timestamp: {value!r}"
        ) from exc
    if parsed.utcoffset() is None:
        raise BuildPipelineError(f"retained manifest {field} timestamp has no UTC offset")
    return parsed


def _manifest_artifact(payload: object, config: AppConfig) -> SourceArtifact:
    if not isinstance(payload, dict):
        raise BuildPipelineError("retained manifest source entry must be an object")
    required_strings = ("url", "archive_name", "local_path", "product", "source_table")
    values: dict[str, str] = {}
    for field in required_strings:
        value = payload.get(field)
        if not isinstance(value, str) or not value:
            raise BuildPipelineError(f"retained manifest source {field} must be a non-empty string")
        values[field] = value
    parsed_url = urllib.parse.urlparse(values["url"])
    if parsed_url.scheme != "https" or parsed_url.hostname not in {
        "nemweb.com.au",
        "www.nemweb.com.au",
    }:
        raise BuildPipelineError(
            f"retained manifest source is not an official HTTPS NEMWEB URL: {values['url']}"
        )
    local_path = Path(values["local_path"]).resolve()
    raw_root = config.raw_cache_path.resolve()
    if local_path != raw_root and raw_root not in local_path.parents:
        raise BuildPipelineError(
            f"retained manifest source path escapes configured raw cache: {local_path}"
        )
    try:
        product = Product(values["product"])
    except ValueError as exc:
        raise BuildPipelineError(
            f"retained manifest source has unsupported product {values['product']!r}"
        ) from exc
    basis_value = payload.get("availability_basis")
    try:
        basis = AvailabilityBasis(basis_value) if basis_value is not None else None
    except ValueError as exc:
        raise BuildPipelineError(
            f"retained manifest source has unsupported availability basis {basis_value!r}"
        ) from exc
    size_value = payload.get("size")
    if size_value is not None and (not isinstance(size_value, int) or size_value <= 0):
        raise BuildPipelineError("retained manifest source size must be a positive integer or null")
    checksum_value = payload.get("sha256")
    if checksum_value is not None and (
        not isinstance(checksum_value, str)
        or len(checksum_value) != 64
        or any(character not in "0123456789abcdef" for character in checksum_value)
    ):
        raise BuildPipelineError(
            "retained manifest source SHA-256 must be 64 lowercase hexadecimal characters or null"
        )
    return SourceArtifact(
        url=values["url"],
        archive_name=values["archive_name"],
        local_path=local_path,
        product=product,
        source_table=values["source_table"],
        historical_available_at=_optional_manifest_datetime(
            payload.get("historical_available_at"), field="historical_available_at"
        ),
        availability_basis=basis,
        size=size_value,
        sha256=checksum_value,
        retrieved_at=_optional_manifest_datetime(payload.get("retrieved_at"), field="retrieved_at"),
    )


def _retained_manifest_catalog(
    manifest_path: Path,
    *,
    delivery_date: date,
    coverage: CandidateSourceCoverage,
    config: AppConfig,
) -> CatalogResult | None:
    """Read a previous same-day catalog without treating it as market source data."""
    if not manifest_path.is_file():
        return None
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise BuildPipelineError(
            f"cannot read retained day manifest {manifest_path}: {exc}"
        ) from exc
    if not isinstance(payload, dict):
        raise BuildPipelineError("retained day manifest root must be an object")
    if payload.get("manifest_schema_version") != MANIFEST_SCHEMA_VERSION:
        raise BuildPipelineError("retained day manifest has an unsupported schema version")
    if payload.get("requested_delivery_day") != delivery_date.isoformat():
        raise BuildPipelineError("retained manifest delivery day does not match the requested day")
    if payload.get("region") != config.region_id:
        raise BuildPipelineError("retained manifest region does not match configuration")
    coverage_payload = payload.get("candidate_source_coverage")
    if not isinstance(coverage_payload, dict) or (
        coverage_payload.get("source_start") != coverage.source_start.isoformat()
        or coverage_payload.get("source_end") != coverage.source_end.isoformat()
    ):
        raise BuildPipelineError("retained manifest candidate source coverage does not match")
    source_payloads = payload.get("sources")
    if not isinstance(source_payloads, list) or not source_payloads:
        raise BuildPipelineError("retained manifest has no source catalog")
    artifacts = tuple(_manifest_artifact(item, config) for item in source_payloads)
    identities = {(item.url, item.archive_name, item.source_table) for item in artifacts}
    if len(identities) != len(artifacts):
        raise BuildPipelineError("retained manifest source catalog has duplicate identities")
    catalog_urls_payload = payload.get("catalog_urls", [])
    if not isinstance(catalog_urls_payload, list) or not all(
        isinstance(item, str) for item in catalog_urls_payload
    ):
        raise BuildPipelineError("retained manifest catalog URLs must be a list of strings")
    return CatalogResult(
        coverage=coverage,
        artifacts=artifacts,
        catalog_urls=tuple(catalog_urls_payload),
    )


def _prior_artifact_for(
    artifact: SourceArtifact,
    prior_by_url: dict[str, SourceArtifact],
) -> SourceArtifact | None:
    prior = prior_by_url.get(artifact.url)
    if prior is None:
        return None
    if (
        prior.archive_name != artifact.archive_name
        or prior.local_path.resolve() != artifact.local_path.resolve()
        or prior.product is not artifact.product
        or prior.source_table != artifact.source_table
    ):
        return None
    return prior


def _source_key(pointer: SourcePointer) -> tuple[str, str]:
    return pointer.archive_name, pointer.member_name


def _unique_index(
    items: tuple[object, ...],
    key: Callable[[object], object],
    *,
    label: str,
) -> dict[object, object]:
    result: dict[object, object] = {}
    for item in items:
        natural_key = key(item)
        existing = result.get(natural_key)
        if existing is not None:
            raise BuildPipelineError(
                f"duplicate/conflicting {label} natural key {natural_key!r}; "
                f"records: {existing!r} and {item!r}"
            )
        result[natural_key] = item
    return result


def _effective_offsets(
    components: tuple[RawScenarioComponent, ...],
    tracking: tuple[RawScenarioTracking, ...],
    source_ids: dict[tuple[str, str], int],
) -> tuple[ScenarioOffset, ...]:
    authorised = {(row.product, row.effective_from, row.effective_version) for row in tracking}
    unique_components: dict[tuple[Product, str, str, str], RawScenarioComponent] = {}
    for component in components:
        natural_key = (
            component.product,
            component.effective_version,
            component.scenario_id,
            component.region_id,
        )
        existing = unique_components.get(natural_key)
        if existing is not None:
            if (
                existing.effective_from != component.effective_from
                or existing.delta_mw != component.delta_mw
            ):
                raise BuildPipelineError(
                    f"conflicting scenario mapping natural key {natural_key!r}"
                )
            existing_source = (
                existing.source.archive_name,
                existing.source.member_name,
                existing.source.row_number,
            )
            candidate_source = (
                component.source.archive_name,
                component.source.member_name,
                component.source.row_number,
            )
            if candidate_source < existing_source:
                unique_components[natural_key] = component
            continue
        unique_components[natural_key] = component
    canonical_components = tuple(unique_components.values())
    dates: dict[Product, list[datetime]] = defaultdict(list)
    for component in canonical_components:
        key = (component.product, component.effective_from, component.effective_version)
        if key not in authorised:
            raise BuildPipelineError(
                "scenario mapping component does not join to an authorised tracking version: "
                f"{key} at {component.source.member_name}:{component.source.row_number}"
            )
        if component.delta_mw is None:
            raise BuildPipelineError(
                "scenario mapping has invalid/blank delta at "
                f"{component.source.member_name}:{component.source.row_number}"
            )
        dates[component.product].append(component.effective_from)
    distinct_dates = {product: tuple(sorted(set(values))) for product, values in dates.items()}
    result: list[ScenarioOffset] = []
    for component in canonical_components:
        product_dates = distinct_dates[component.product]
        position = product_dates.index(component.effective_from)
        effective_to = product_dates[position + 1] if position + 1 < len(product_dates) else None
        source_id = source_ids.get(_source_key(component.source))
        if source_id is None:
            raise BuildPipelineError(
                f"mapping source member was not registered: {component.source}"
            )
        result.append(
            ScenarioOffset(
                product=component.product,
                effective_version=component.effective_version,
                effective_from=component.effective_from,
                effective_to=effective_to,
                scenario_id=component.scenario_id,
                region_id=component.region_id,
                delta_mw=component.delta_mw,
                source_id=source_id,
                source_member=component.source.member_name,
                source_row=component.source.row_number,
            )
        )
    return tuple(result)


def _mapping_for_run(
    offsets: tuple[ScenarioOffset, ...],
    product: Product,
    run_timestamp: datetime,
    region_id: str,
) -> dict[str, float]:
    active_versions = {
        offset.effective_version
        for offset in offsets
        if offset.product is product
        and (offset.effective_from is None or offset.effective_from <= run_timestamp)
        and (offset.effective_to is None or run_timestamp < offset.effective_to)
    }
    if len(active_versions) != 1:
        raise BuildPipelineError(
            f"expected one effective {product} scenario version at {run_timestamp}; "
            f"found {sorted(active_versions)}"
        )
    version = next(iter(active_versions))
    selected = select_effective_offsets(
        offsets,
        product=product,
        at=run_timestamp,
        effective_version=version,
        region_id=region_id,
    )
    mapping = {row.scenario_id: row.delta_mw for row in selected}
    observed_shocks = set(mapping.values())
    expected_count = EXPECTED_SCENARIO_COUNTS[product]
    if len(mapping) != expected_count or len(observed_shocks) != expected_count:
        raise ScenarioMappingError(
            f"effective {product} mapping for {region_id} has {len(mapping)} scenarios and "
            f"{len(observed_shocks)} distinct non-zero shocks; expected {expected_count}"
        )
    return mapping


def _mapping_version_for_scenario(
    offsets: tuple[ScenarioOffset, ...],
    *,
    product: Product,
    scenario_id: str,
    region_id: str,
    run_timestamp: datetime,
) -> str:
    matching = tuple(
        offset
        for offset in offsets
        if offset.product is product
        and offset.scenario_id == scenario_id
        and offset.region_id == region_id
        and (offset.effective_from is None or offset.effective_from <= run_timestamp)
        and (offset.effective_to is None or run_timestamp < offset.effective_to)
    )
    versions = {offset.effective_version for offset in matching}
    if len(versions) != 1:
        raise BuildPipelineError(
            f"expected one effective mapping version for {product} scenario {scenario_id} "
            f"at {run_timestamp}; found {sorted(versions)}"
        )
    return next(iter(versions))


def _p5_curves(
    scans: tuple[CanonicalArtifactScan, ...],
    offsets: tuple[ScenarioOffset, ...],
    source_ids: dict[tuple[str, str], int],
    store: SQLiteStore,
    region_id: str,
) -> tuple[NativeCurve, ...]:
    sensitivities = tuple(
        item for scan in scans for item in scan.sensitivities if item.product is Product.P5
    )
    bases = tuple(item for scan in scans for item in scan.p5_bases)
    base_index = _unique_index(
        bases,
        lambda item: (
            item.run_id,
            item.target_datetime,
            item.region_id,
            item.intervention,
        ),
        label="P5 base",
    )
    _unique_index(
        sensitivities,
        lambda item: (
            item.run_id,
            item.target_datetime,
            item.region_id,
            item.intervention,
            item.available_at,
        ),
        label="P5 sensitivity",
    )
    result: list[NativeCurve] = []
    for sensitivity in sorted(
        sensitivities,
        key=lambda item: (item.target_datetime, item.available_at, item.run_id),
    ):
        base = base_index.get(
            (
                sensitivity.run_id,
                sensitivity.target_datetime,
                sensitivity.region_id,
                sensitivity.intervention,
            )
        )
        missing_base = not isinstance(base, CanonicalRegionalBase)
        mapping_error: str | None = None
        try:
            mapping = _mapping_for_run(offsets, Product.P5, sensitivity.run_timestamp, region_id)
        except (BuildPipelineError, ScenarioMappingError) as exc:
            mapping = {}
            mapping_error = f"invalid effective P5 scenario mapping: {exc}"
        by_scenario = {point.scenario_id: point for point in sensitivity.scenario_prices}
        requirement_source_id = (
            None if missing_base else source_ids[_source_key(base.requirement_source)]
        )
        sensitivity_rows: list[SensitivityPriceRecord] = []
        for scenario_id in mapping:
            point = by_scenario.get(scenario_id)
            if point is None:
                continue
            sensitivity_rows.append(
                SensitivityPriceRecord(
                    product=Product.P5,
                    run_id=sensitivity.run_id,
                    run_timestamp=sensitivity.run_timestamp,
                    target_datetime=sensitivity.target_datetime,
                    region_id=sensitivity.region_id,
                    intervention=sensitivity.intervention,
                    scenario_id=scenario_id,
                    mapping_version=_mapping_version_for_scenario(
                        offsets,
                        product=Product.P5,
                        scenario_id=scenario_id,
                        region_id=region_id,
                        run_timestamp=sensitivity.run_timestamp,
                    ),
                    scenario_rrp_per_mwh=point.price_per_mwh,
                    available_at=sensitivity.available_at,
                    availability_basis=sensitivity.availability_basis,
                    source_id=source_ids[_source_key(point.source)],
                    source_member=point.source.member_name,
                    source_row=point.source.row_number,
                    source_column=point.source.column_name,
                )
            )
        curve = construct_native_curve(
            vintage_id=None,
            base=BaseRegionalRecord(
                product=Product.P5,
                run_id=sensitivity.run_id if missing_base else base.run_id,
                run_timestamp=(sensitivity.run_timestamp if missing_base else base.run_timestamp),
                target_datetime=(
                    sensitivity.target_datetime if missing_base else base.target_datetime
                ),
                region_id=sensitivity.region_id if missing_base else base.region_id,
                intervention=(sensitivity.intervention if missing_base else base.intervention),
                total_demand_mw=None if missing_base else base.total_demand_mw,
                dispatchable_load_mw=(None if missing_base else base.dispatchable_load_mw),
                base_rrp_per_mwh=None if missing_base else base.base_rrp_per_mwh,
                source_id=requirement_source_id,
                source_member=(
                    "missing exact P5 base" if missing_base else base.requirement_source.member_name
                ),
                source_row=(1 if missing_base else base.requirement_source.row_number),
                rrp_source_id=(None if missing_base else source_ids[_source_key(base.rrp_source)]),
                rrp_source_member=(None if missing_base else base.rrp_source.member_name),
                rrp_source_row=(None if missing_base else base.rrp_source.row_number),
            ),
            sensitivities=tuple(sensitivity_rows),
            scenario_shocks=mapping,
        )
        if mapping_error is not None:
            sensitivity_source_id = next(
                (
                    source_ids.get(_source_key(point.source))
                    for point in sensitivity.scenario_prices
                ),
                None,
            )
            curve = replace(
                curve,
                available_at=sensitivity.available_at,
                availability_basis=sensitivity.availability_basis,
                quality_status=CurveQualityStatus.FAILED,
                unavailable_reason=f"{mapping_error}; {curve.unavailable_reason}",
                sensitivity_source_id=sensitivity_source_id,
                timing_warning=(
                    "P5 availability uses sensitivity LASTCHANGED as a proxy, "
                    "not an exact publication time"
                ),
            )
        if missing_base:
            reason = "missing exact P5 base record"
            curve = replace(
                curve,
                unavailable_reason=f"{reason}; {curve.unavailable_reason}",
            )
        result.append(curve)
    vintage_ids = store.upsert_native_curves(result)
    return store.load_native_curves(vintage_ids)


def _p30_key(item: CanonicalSensitivity | PartialP30Base) -> tuple[object, ...]:
    return (
        item.run_id,
        item.target_datetime,
        item.region_id,
        item.intervention,
        item.period_id,
    )


def _p30_curves(
    scans: tuple[CanonicalArtifactScan, ...],
    offsets: tuple[ScenarioOffset, ...],
    source_ids: dict[tuple[str, str], int],
    store: SQLiteStore,
    region_id: str,
) -> tuple[NativeCurve, ...]:
    sensitivities = tuple(
        item for scan in scans for item in scan.sensitivities if item.product is Product.P30
    )
    prices = tuple(item for scan in scans for item in scan.p30_price_bases)
    regions = tuple(item for scan in scans for item in scan.p30_region_bases)
    price_index = _unique_index(prices, _p30_key, label="P30 price base")
    region_index = _unique_index(regions, _p30_key, label="P30 regional base")
    _unique_index(
        sensitivities,
        lambda item: (*_p30_key(item), item.available_at),
        label="P30 sensitivity publication",
    )
    result: list[NativeCurve] = []
    for sensitivity in sorted(
        sensitivities,
        key=lambda item: (item.target_datetime, item.available_at, item.run_id),
    ):
        key = _p30_key(sensitivity)
        price = price_index.get(key)
        region = region_index.get(key)
        missing_price = not isinstance(price, PartialP30Base)
        missing_region = not isinstance(region, PartialP30Base)
        mapping_error = None
        try:
            mapping = _mapping_for_run(offsets, Product.P30, sensitivity.run_timestamp, region_id)
        except (BuildPipelineError, ScenarioMappingError) as exc:
            mapping = {}
            mapping_error = f"invalid effective P30 scenario mapping: {exc}"
        by_scenario = {point.scenario_id: point for point in sensitivity.scenario_prices}
        sensitivity_rows: list[SensitivityPriceRecord] = []
        for scenario_id in mapping:
            point = by_scenario.get(scenario_id)
            if point is None:
                continue
            sensitivity_rows.append(
                SensitivityPriceRecord(
                    product=Product.P30,
                    run_id=sensitivity.run_id,
                    run_timestamp=sensitivity.run_timestamp,
                    target_datetime=sensitivity.target_datetime,
                    region_id=sensitivity.region_id,
                    intervention=sensitivity.intervention,
                    scenario_id=scenario_id,
                    mapping_version=_mapping_version_for_scenario(
                        offsets,
                        product=Product.P30,
                        scenario_id=scenario_id,
                        region_id=region_id,
                        run_timestamp=sensitivity.run_timestamp,
                    ),
                    scenario_rrp_per_mwh=point.price_per_mwh,
                    available_at=sensitivity.available_at,
                    availability_basis=sensitivity.availability_basis,
                    source_id=source_ids[_source_key(point.source)],
                    source_member=point.source.member_name,
                    source_row=point.source.row_number,
                    source_column=point.source.column_name,
                )
            )
        curve = construct_native_curve(
            vintage_id=None,
            base=BaseRegionalRecord(
                product=Product.P30,
                run_id=sensitivity.run_id,
                run_timestamp=sensitivity.run_timestamp,
                target_datetime=sensitivity.target_datetime,
                region_id=sensitivity.region_id,
                intervention=sensitivity.intervention,
                total_demand_mw=None if missing_region else region.total_demand_mw,
                dispatchable_load_mw=(None if missing_region else region.dispatchable_load_mw),
                base_rrp_per_mwh=(None if missing_price else price.base_rrp_per_mwh),
                source_id=(None if missing_region else source_ids[_source_key(region.source)]),
                source_member=(
                    "missing exact P30 regional base"
                    if missing_region
                    else region.source.member_name
                ),
                source_row=(1 if missing_region else region.source.row_number),
                rrp_source_id=(None if missing_price else source_ids[_source_key(price.source)]),
                rrp_source_member=(None if missing_price else price.source.member_name),
                rrp_source_row=(None if missing_price else price.source.row_number),
            ),
            sensitivities=tuple(sensitivity_rows),
            scenario_shocks=mapping,
        )
        if mapping_error is not None:
            sensitivity_source_id = next(
                (
                    source_ids.get(_source_key(point.source))
                    for point in sensitivity.scenario_prices
                ),
                None,
            )
            curve = replace(
                curve,
                available_at=sensitivity.available_at,
                availability_basis=sensitivity.availability_basis,
                quality_status=CurveQualityStatus.FAILED,
                unavailable_reason=f"{mapping_error}; {curve.unavailable_reason}",
                sensitivity_source_id=sensitivity_source_id,
                timing_warning=None,
            )
        if missing_price or missing_region:
            missing_parts = []
            if missing_price:
                missing_parts.append("price")
            if missing_region:
                missing_parts.append("regional")
            reason = f"missing exact P30 {' and '.join(missing_parts)} base record"
            curve = replace(
                curve,
                unavailable_reason=f"{reason}; {curve.unavailable_reason}",
            )
        result.append(curve)
    vintage_ids = store.upsert_native_curves(result)
    return store.load_native_curves(vintage_ids)


def _fingerprint(curve: NativeCurve) -> str:
    content = (
        curve.product.value,
        curve.run_id,
        curve.target_datetime.isoformat(),
        curve.available_at.isoformat(),
        curve.base_requirement_mw,
        curve.base_rrp_per_mwh,
        curve.quality_status.value,
        curve.unavailable_reason,
        tuple(
            (
                point.scenario_id,
                point.shock_mw,
                point.price_per_mwh,
                point.source_point_key,
            )
            for point in curve.points
        ),
    )
    return hashlib.sha256(repr(content).encode()).hexdigest()


def _vintage_availability(curve: NativeCurve) -> VintageAvailability:
    if curve.vintage_id is None:
        raise BuildPipelineError("persistent native curve is missing its vintage ID")
    return VintageAvailability(
        vintage_id=curve.vintage_id,
        product=curve.product,
        target_datetime=curve.target_datetime,
        available_at=curve.available_at,
        natural_key=(
            f"{curve.product.value}:{curve.run_id}:{curve.target_datetime.isoformat()}:"
            f"{curve.region_id}:{curve.intervention}"
        ),
        content_fingerprint=_fingerprint(curve),
    )


def _target_source_coverage(
    targets: tuple[datetime, ...],
    p5_curves: tuple[NativeCurve, ...],
    p30_curves: tuple[NativeCurve, ...],
) -> list[dict[str, object]]:
    grouped: dict[tuple[datetime, Product], list[NativeCurve]] = defaultdict(list)
    for curve in (*p5_curves, *p30_curves):
        grouped[(curve.target_datetime, curve.product)].append(curve)

    def product_summary(target: datetime, product: Product) -> dict[str, object]:
        curves = sorted(
            grouped[(target, product)],
            key=lambda curve: (curve.available_at, curve.run_timestamp, curve.run_id),
        )
        if not curves:
            return {
                "vintage_count": 0,
                "first_run_id": None,
                "first_run_timestamp": None,
                "first_available_at": None,
                "last_run_id": None,
                "last_run_timestamp": None,
                "last_available_at": None,
            }
        return {
            "vintage_count": len(curves),
            "first_run_id": curves[0].run_id,
            "first_run_timestamp": curves[0].run_timestamp,
            "first_available_at": curves[0].available_at,
            "last_run_id": curves[-1].run_id,
            "last_run_timestamp": curves[-1].run_timestamp,
            "last_available_at": curves[-1].available_at,
        }

    return [
        {
            "target_datetime": target,
            Product.P5.value: product_summary(target, Product.P5),
            Product.P30.value: product_summary(target, Product.P30),
        }
        for target in targets
    ]


class DayBuilder:
    """Explicit orchestrator whose collaborators are replaceable in offline tests."""

    def __init__(
        self,
        config: AppConfig,
        *,
        store: SQLiteStore | None = None,
        catalog: CatalogCallable = discover_official_artifacts,
        downloader: Callable[..., object] = download_artifact,
        scanner: ScanCallable = scan_artifact,
        size_probe: Callable[[object, AppConfig], int] = probe_content_length,
        free_space: Callable[[Path], int] | None = None,
        progress: ProgressCallback | None = None,
    ) -> None:
        self.config = config
        self.store = store or SQLiteStore(config.database_path)
        self.catalog = catalog
        self.downloader = downloader
        self.scanner = scanner
        self.size_probe = size_probe
        self.free_space = free_space or (lambda path: shutil.disk_usage(path).free)
        self.progress = progress

    def _phase(self, message: str) -> None:
        LOGGER.info(message)
        if self.progress is not None:
            self.progress(message)

    def _failed_result(
        self,
        delivery_date: date,
        source_start: date,
        source_end: date,
        manifest_path: Path,
        summary: str,
        *,
        warning_count: int = 0,
        rejection_count: int = 0,
    ) -> BuildResult:
        return BuildResult(
            delivery_date=delivery_date,
            region_id=self.config.region_id,
            derived_source_start=source_start,
            derived_source_end=source_end,
            source_file_count=0,
            source_member_count=0,
            source_record_count=0,
            target_count=288,
            p5_vintage_count=0,
            p30_vintage_count=0,
            native_point_count=0,
            as_of_state_count=0,
            composite_available_count=0,
            fusion_failure_count=0,
            warning_count=warning_count,
            rejection_count=rejection_count,
            manifest_path=manifest_path.resolve(),
            database_path=self.config.database_path.resolve(),
            status=BuildStatus.FAILED,
            summary=summary,
        )

    def build_day(self, delivery_date: date | str) -> BuildResult:
        day = parse_delivery_date(delivery_date)
        started_at = _now()
        coverage = derive_candidate_coverage(day)
        manifest_stem = _manifest_stem(day, self.config.region_id)
        manifest_path = (self.config.manifest_path / f"{manifest_stem}.manifest.json").resolve()
        targets = delivery_targets(day)
        manifest: dict[str, object] = {
            "manifest_schema_version": MANIFEST_SCHEMA_VERSION,
            "application_version": __version__,
            "database_schema_version": SCHEMA_VERSION,
            "parser_version": PARSER_VERSION,
            "composite_method_version": COMPOSITE_METHOD_VERSION,
            "requested_delivery_day": day,
            "region": self.config.region_id,
            "nem_timezone": NEM_TIMEZONE_LABEL,
            "candidate_source_coverage": asdict(coverage),
            "build_started_at": started_at,
            "build_status": BuildStatus.RUNNING,
            "warnings": [],
            "rejections": [],
            "sources": [],
        }
        self._phase(
            f"Building delivery day {day}; source coverage derived as "
            f"{coverage.source_start} to {coverage.source_end}."
        )
        self.store.initialize()
        preserve_success_manifest = day in self.store.available_delivery_days(
            region_id=self.config.region_id
        )
        build_run_id = self.store.start_build(
            delivery_date=day,
            region_id=self.config.region_id,
            derived_source_start=coverage.source_start,
            derived_source_end=coverage.source_end,
            manifest_path=manifest_path,
            started_at=started_at,
        )
        failure_manifest_path = (
            self.config.manifest_path / f"{manifest_stem}.failed-{build_run_id}.manifest.json"
            if preserve_success_manifest
            else manifest_path
        ).resolve()
        warnings: list[BuildWarning] = []
        rejection_count = 0
        try:
            self._phase("Phase 2/16: generated 288 fixed-AEST delivery targets.")
            if len(targets) != 288:
                raise BuildPipelineError(f"target generator returned {len(targets)}, expected 288")

            self._phase("Phase 3/16: discovering official table-level source artifacts.")
            prior_catalog: CatalogResult | None = None
            prior_manifest_problem: str | None = None
            try:
                prior_catalog = _retained_manifest_catalog(
                    manifest_path,
                    delivery_date=day,
                    coverage=coverage,
                    config=self.config,
                )
            except BuildPipelineError as exc:
                prior_manifest_problem = str(exc)
            if prior_catalog is not None:
                manifest["catalog_urls"] = prior_catalog.catalog_urls
                manifest["sources"] = [_artifact_manifest(item) for item in prior_catalog.artifacts]

            catalog_basis = "official_live_catalog"
            try:
                catalog = self.catalog(day, self.config)
            except SourceDiscoveryError as exc:
                if prior_catalog is None:
                    detail = prior_manifest_problem or "no retained same-day manifest exists"
                    raise SourceDiscoveryError(
                        f"{exc}; offline catalog reuse is unavailable: {detail}"
                    ) from exc
                unusable = [
                    artifact.archive_name
                    for artifact in prior_catalog.artifacts
                    if not artifact.local_path.is_file()
                    or artifact.size is None
                    or artifact.sha256 is None
                ]
                if unusable:
                    raise SourceDiscoveryError(
                        f"{exc}; retained manifest catalog is incomplete for offline reuse; "
                        f"missing file, size, or checksum for: {', '.join(unusable)}"
                    ) from exc
                catalog = prior_catalog
                catalog_basis = "retained_manifest_offline"
                warning = BuildWarning(
                    "OFFLINE_CATALOG_REUSE",
                    "Official catalog discovery was unavailable; reused the checksummed "
                    "same-day retained manifest catalog and verified every cached archive",
                )
                warnings.append(warning)
                self.store.record_build_warning(build_run_id, warning)

            if catalog.coverage != coverage:
                raise BuildPipelineError("catalog source coverage conflicts with derived coverage")
            prior_by_url = (
                {artifact.url: artifact for artifact in prior_catalog.artifacts}
                if prior_catalog is not None
                else {}
            )
            probed_artifacts: list[SourceArtifact] = []
            missing_bytes = 0
            for artifact in catalog.artifacts:
                prior = _prior_artifact_for(artifact, prior_by_url)
                if artifact.local_path.is_file() and prior is not None and prior.size is not None:
                    size = prior.size
                else:
                    size = self.size_probe(artifact, self.config)
                probed = replace(
                    artifact,
                    size=size,
                    sha256=prior.sha256 if prior is not None else None,
                    retrieved_at=prior.retrieved_at if prior is not None else None,
                )
                probed_artifacts.append(probed)
                if not artifact.local_path.is_file():
                    missing_bytes += size
            manifest["catalog_urls"] = catalog.catalog_urls
            manifest["catalog_basis"] = catalog_basis
            manifest["sources"] = [_artifact_manifest(item) for item in probed_artifacts]
            free_bytes = self.free_space(self.config.data_dir)
            manifest["download_preflight"] = {
                "missing_compressed_bytes": missing_bytes,
                "minimum_working_reserve_bytes": MINIMUM_WORKING_RESERVE_BYTES,
                "free_bytes": free_bytes,
            }
            if missing_bytes + MINIMUM_WORKING_RESERVE_BYTES > free_bytes:
                raise DownloadError(
                    "Insufficient disk space for immutable official sources: "
                    f"{missing_bytes:,} missing compressed bytes plus "
                    f"{MINIMUM_WORKING_RESERVE_BYTES:,} working-reserve bytes, but only "
                    f"{free_bytes:,} bytes are free on "
                    f"{self.config.data_dir.anchor or self.config.data_dir}"
                )

            self._phase("Phase 4/16: downloading only missing official archives.")
            retained: list[SourceArtifact] = []
            for artifact in probed_artifacts:
                prior = _prior_artifact_for(artifact, prior_by_url)
                downloaded = self.downloader(
                    artifact,
                    self.config,
                    expected_sha256=prior.sha256 if prior is not None else None,
                )
                if not isinstance(downloaded, SourceArtifact):
                    raise BuildPipelineError(
                        f"downloader returned unsupported result for {artifact.url}"
                    )
                retained.append(downloaded)
            retained_artifacts = tuple(retained)
            manifest["sources"] = [_artifact_manifest(item) for item in retained_artifacts]

            self._phase("Phase 5/16: checksums and ZIP member paths verified.")
            target_set = frozenset(targets)
            scans: list[CanonicalArtifactScan] = []
            for artifact in retained_artifacts:
                self._phase(f"Parsing {artifact.archive_name}.")
                scans.append(
                    self.scanner(
                        artifact,
                        targets=target_set,
                        region_id=self.config.region_id,
                    )
                )
            scan_tuple = tuple(scans)

            self._phase("Phases 6-9/16: registering members and canonical source rows.")
            source_ids: dict[tuple[str, str], int] = {}
            source_member_count = 0
            source_record_count = 0
            source_member_manifest: list[dict[str, object]] = []
            for scan in scan_tuple:
                source_record_count += scan.source_record_count
                rejection_count += scan.intervention_rejection_count
                if scan.intervention_rejection_count:
                    self.store.record_rejection(
                        build_run_id=build_run_id,
                        source_table=scan.artifact.source_table,
                        reason_code="INTERVENTION_EXCLUDED",
                        reason=(
                            f"{scan.intervention_rejection_count} intervention row(s) excluded "
                            "from the non-intervention MVP"
                        ),
                    )
                for message in scan.numeric_messages:
                    warning = BuildWarning(
                        "INVALID_NUMERIC_SOURCE_VALUE", message, scan.artifact.url
                    )
                    warnings.append(warning)
                    self.store.record_build_warning(build_run_id, warning)
                for member in scan.members:
                    availability = p30_member_publication(member.member_name)
                    member_artifact = replace(
                        scan.artifact,
                        historical_available_at=(
                            availability
                            if scan.artifact.product is Product.P30
                            and scan.artifact.source_table == "PREDISPATCHPRICESENSITIVITIES"
                            else None
                        ),
                        availability_basis=(
                            AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP
                            if availability is not None
                            and scan.artifact.source_table == "PREDISPATCHPRICESENSITIVITIES"
                            else None
                        ),
                    )
                    source_id = self.store.upsert_source_file(
                        SourceMember(
                            source_id=None,
                            artifact=member_artifact,
                            member_name=member.member_name,
                            source_table=member.source_table,
                            table_version=member.table_version,
                            row_count=member.record_count,
                        ),
                        parser_version=PARSER_VERSION,
                    )
                    self.store.link_source_to_build(build_run_id, source_id)
                    source_ids[(scan.artifact.archive_name, member.member_name)] = source_id
                    source_member_count += 1
                    source_member_manifest.append(
                        {
                            "archive_name": scan.artifact.archive_name,
                            "archive_url": scan.artifact.url,
                            "archive_sha256": scan.artifact.sha256,
                            "archive_size": scan.artifact.size,
                            "member_name": member.member_name,
                            "source_table": member.source_table,
                            "table_version": member.table_version,
                            "row_count": member.record_count,
                            "historical_available_at": availability,
                            "availability_basis": (
                                AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP
                                if availability is not None
                                else None
                            ),
                        }
                    )

            components = tuple(item for scan in scan_tuple for item in scan.scenario_components)
            tracking = tuple(item for scan in scan_tuple for item in scan.scenario_tracking)
            offsets = _effective_offsets(components, tracking, source_ids)
            for offset in offsets:
                self.store.upsert_scenario_offset(offset)

            self._phase("Phase 10/16: constructing independent native P5 and P30 vintages.")
            p5_curves = _p5_curves(
                scan_tuple,
                offsets,
                source_ids,
                self.store,
                self.config.region_id,
            )
            p30_curves = _p30_curves(
                scan_tuple,
                offsets,
                source_ids,
                self.store,
                self.config.region_id,
            )
            if p5_curves:
                proxy_warning = BuildWarning(
                    "P5_LASTCHANGED_PROXY",
                    "P5 sensitivity LASTCHANGED is a conservative availability proxy, not an "
                    "exact public publication timestamp",
                )
                warnings.append(proxy_warning)
                self.store.record_build_warning(build_run_id, proxy_warning)
                crosscheck_warning = BuildWarning(
                    "P5_BASE_PUBLICATION_CROSSCHECK_NOT_RETAINED",
                    "The normal bounded build does not retain the much larger daily P5 report "
                    "archive; base publication cross-check evidence is therefore not available "
                    "for every row",
                )
                warnings.append(crosscheck_warning)
                self.store.record_build_warning(build_run_id, crosscheck_warning)

            by_target: dict[tuple[datetime, Product], list[VintageAvailability]] = defaultdict(list)
            for curve in (*p5_curves, *p30_curves):
                by_target[(curve.target_datetime, curve.product)].append(
                    _vintage_availability(curve)
                )

            self._phase("Phase 11/16: building strict five-minute as-of ID references.")
            state_ids: list[int] = []
            state_records: list[tuple[int, object]] = []
            for target in targets:
                references = build_asof_references(
                    target,
                    tuple(by_target[(target, Product.P5)]),
                    tuple(by_target[(target, Product.P30)]),
                )
                writes = tuple(
                    AsofStateWrite(
                        target_datetime=reference.target_datetime,
                        as_of_datetime=reference.as_of_datetime,
                        latest_p5_vintage_id=reference.p5_vintage_id,
                        latest_p30_vintage_id=reference.p30_vintage_id,
                        native_target_compatible=reference.native_p30_compatible,
                        availability_status=reference.availability_status,
                        region_id=self.config.region_id,
                    )
                    for reference in references
                )
                ids = self.store.upsert_asof_states(writes)
                state_ids.extend(ids)
                state_records.extend(zip(ids, references, strict=True))

            self._phase("Phase 12/16: caching versioned composite outcomes and lineage.")
            composite_available = 0
            fusion_failures = 0
            native_by_id = {
                curve.vintage_id: curve
                for curve in (*p5_curves, *p30_curves)
                if curve.vintage_id is not None
            }
            derived_batch: list[DerivedCurveWrite] = []
            for state_id, reference in state_records:
                p5 = (
                    native_by_id[reference.p5_vintage_id]
                    if reference.p5_vintage_id is not None
                    else None
                )
                p30 = (
                    native_by_id[reference.p30_vintage_id]
                    if reference.p30_vintage_id is not None
                    else None
                )
                calculation = calculate_composite(
                    p5,
                    p30,
                    target_datetime=reference.target_datetime,
                    as_of_datetime=reference.as_of_datetime,
                )
                derived_batch.append(
                    DerivedCurveWrite(
                        asof_state_id=state_id,
                        curve=calculation.curve,
                        gap_minus_200=calculation.gap_minus_200,
                        gap_plus_200=calculation.gap_plus_200,
                    )
                )
                if len(derived_batch) >= 500:
                    self.store.upsert_derived_curves(derived_batch)
                    derived_batch.clear()
                if calculation.curve.status is FusionStatus.COMPOSITE_AVAILABLE_UNCALIBRATED:
                    composite_available += 1
                else:
                    fusion_failures += 1
            if derived_batch:
                self.store.upsert_derived_curves(derived_batch)

            self._phase("Phases 13-14/16: running integrity, timing, and January audits.")
            integrity = self.store.integrity_report()
            if not integrity.ok:
                raise BuildPipelineError(f"database integrity audit failed: {integrity!r}")
            audit = run_delivery_day_audit(self.store, day, region_id=self.config.region_id)
            for metric in audit.metrics:
                if not metric.matches:
                    warning = BuildWarning(
                        "AUDIT_MISMATCH",
                        f"{metric.name}: expected {metric.expected}, actual {metric.actual}, "
                        f"difference {metric.difference}; {metric.explanation}",
                    )
                    warnings.append(warning)
                    self.store.record_build_warning(build_run_id, warning)

            native_point_count = sum(len(curve.points) for curve in (*p5_curves, *p30_curves))
            finished_at = _now()
            summary = (
                f"Built {len(targets)} targets, {len(p5_curves)} P5 vintages, "
                f"{len(p30_curves)} P30 vintages, and {len(state_ids)} as-of states"
            )
            result = BuildResult(
                delivery_date=day,
                region_id=self.config.region_id,
                derived_source_start=coverage.source_start,
                derived_source_end=coverage.source_end,
                source_file_count=len(retained_artifacts),
                source_member_count=source_member_count,
                source_record_count=source_record_count,
                target_count=len(targets),
                p5_vintage_count=len(p5_curves),
                p30_vintage_count=len(p30_curves),
                native_point_count=native_point_count,
                as_of_state_count=len(state_ids),
                composite_available_count=composite_available,
                fusion_failure_count=fusion_failures,
                warning_count=len(warnings),
                rejection_count=rejection_count,
                manifest_path=manifest_path,
                database_path=self.config.database_path.resolve(),
                status=BuildStatus.SUCCESS,
                summary=summary,
            )
            manifest.update(
                {
                    "actual_source_coverage": {
                        "first_available_at": min(
                            curve.available_at for curve in (*p5_curves, *p30_curves)
                        ),
                        "last_available_at": max(
                            curve.available_at for curve in (*p5_curves, *p30_curves)
                        ),
                    },
                    "target_source_coverage": _target_source_coverage(
                        targets, p5_curves, p30_curves
                    ),
                    "sources": [_artifact_manifest(item) for item in retained_artifacts],
                    "source_members": source_member_manifest,
                    "build_finished_at": finished_at,
                    "build_status": BuildStatus.SUCCESS,
                    "warnings": [asdict(item) for item in warnings],
                    "rejection_counts": {"total": rejection_count},
                    "audit_counts": [asdict(metric) for metric in audit.metrics],
                    "database_integrity": asdict(integrity),
                    "build_result": asdict(result),
                }
            )
            self._phase("Phase 15/16: writing deterministic manifest and build summary.")
            _write_json_atomic(manifest_path, manifest)
            self.store.finish_build(build_run_id, result, finished_at=finished_at)
            self._phase("Phase 16/16: build marked successful after integrity checks.")
            return result
        except Exception as exc:
            finished_at = _now()
            summary = f"Build failed: {type(exc).__name__}: {exc}"
            result = self._failed_result(
                day,
                coverage.source_start,
                coverage.source_end,
                failure_manifest_path,
                summary,
                warning_count=len(warnings),
                rejection_count=rejection_count,
            )
            manifest.update(
                {
                    "build_finished_at": finished_at,
                    "build_status": BuildStatus.FAILED,
                    "failure": {"type": type(exc).__name__, "message": str(exc)},
                    "warnings": [asdict(item) for item in warnings],
                    "rejection_counts": {"total": rejection_count},
                    "build_result": asdict(result),
                }
            )
            _write_json_atomic(failure_manifest_path, manifest)
            self.store.fail_build(
                build_run_id,
                summary,
                warning_count=len(warnings),
                rejection_count=rejection_count,
                manifest_path=failure_manifest_path,
                finished_at=finished_at,
            )
            self._phase(summary)
            return result
        except KeyboardInterrupt:
            finished_at = _now()
            summary = "Build interrupted by user"
            manifest.update(
                {
                    "build_finished_at": finished_at,
                    "build_status": BuildStatus.FAILED,
                    "failure": {"type": "KeyboardInterrupt", "message": summary},
                }
            )
            _write_json_atomic(failure_manifest_path, manifest)
            self.store.fail_build(
                build_run_id,
                summary,
                manifest_path=failure_manifest_path,
                finished_at=finished_at,
            )
            raise


def build_day(
    delivery_date: date | str,
    *,
    config: AppConfig | None = None,
    progress: ProgressCallback | None = None,
) -> BuildResult:
    """Public application contract for a configured official-source build."""
    active_config = config or load_config()
    return DayBuilder(active_config, progress=progress).build_day(delivery_date)
