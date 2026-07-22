"""Reusable offline databases built from the checked official 12:30 extraction.

The JSON files in ``fixtures/checked_1230`` are bounded extractions of official
AEMO/NEMWEB rows, not substitutes for the full-day integration audit.  This
module persists every retained row through the application's SQLite contracts.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from math import isclose
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import pytest

from nem_curve_explorer.config import nem_datetime, parse_nem_datetime
from nem_curve_explorer.curves.composite import calculate_composite
from nem_curve_explorer.curves.native import (
    BaseRegionalRecord,
    SensitivityPriceRecord,
    construct_native_curve,
)
from nem_curve_explorer.curves.service import CurveService
from nem_curve_explorer.models import (
    AvailabilityBasis,
    CurveAvailabilityStatus,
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
from nem_curve_explorer.storage.sqlite_store import (
    AsofStateWrite,
    DerivedCurveWrite,
    SQLiteStore,
)

FIXTURE_RETRIEVED_AT = parse_nem_datetime("2026-07-21 00:00:00")
PARSER_VERSION = "checked-1230-fixture-v1"


@dataclass(frozen=True, slots=True)
class Checked1230Database:
    store: SQLiteStore
    service: CurveService
    target: datetime
    as_of_states: tuple[datetime, ...]
    p5_vintage_ids: tuple[int, ...]
    p30_vintage_ids: tuple[int, ...]
    p5_mapping_version: str
    p30_mapping_version: str
    p5_shocks: tuple[tuple[str, float], ...]
    p30_shocks: tuple[tuple[str, float], ...]


@dataclass(frozen=True, slots=True)
class NonHalfHourDatabase:
    store: SQLiteStore
    service: CurveService
    target: datetime
    as_of: datetime


def _load_json(path: Path) -> dict[str, Any]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise TypeError(f"Fixture root must be an object: {path}")
    return payload


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(64 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _source_datetime(value: str) -> datetime:
    parsed = datetime.strptime(value, "%Y/%m/%d %H:%M:%S")
    return parse_nem_datetime(parsed.isoformat(sep=" "))


def _archive_name(url: str) -> str:
    return unquote(url.rsplit("/", 1)[-1])


def _store_source(
    store: SQLiteStore,
    fixture_path: Path,
    *,
    product: Product,
    url: str,
    archive_name: str,
    member_name: str,
    source_table: str,
    table_version: int,
    sha256: str,
    row_count: int,
    historical_available_at: datetime | None = None,
    availability_basis: AvailabilityBasis | None = None,
    size: int | None = None,
) -> int:
    artifact = SourceArtifact(
        url=url,
        archive_name=archive_name,
        local_path=fixture_path,
        product=product,
        source_table=source_table,
        historical_available_at=historical_available_at,
        availability_basis=availability_basis,
        size=size,
        sha256=sha256,
        retrieved_at=FIXTURE_RETRIEVED_AT,
    )
    return store.upsert_source_file(
        SourceMember(
            source_id=None,
            artifact=artifact,
            member_name=member_name,
            source_table=source_table,
            table_version=table_version,
            row_count=row_count,
        ),
        parser_version=PARSER_VERSION,
    )


def _store_fixture_extract(
    store: SQLiteStore,
    fixture_path: Path,
    *,
    product: Product,
    url: str,
    member_name: str,
    source_table: str,
    table_version: int,
    row_count: int,
) -> int:
    """Store the committed extraction checksum without claiming an archive hash."""
    return _store_source(
        store,
        fixture_path,
        product=product,
        url=f"{url}#checked-fixture-extract",
        archive_name=fixture_path.name,
        member_name=member_name,
        source_table=source_table,
        table_version=table_version,
        sha256=_file_sha256(fixture_path),
        row_count=row_count,
        size=fixture_path.stat().st_size,
    )


def _p5_sources(
    store: SQLiteStore, fixture_path: Path, payload: dict[str, Any]
) -> tuple[int, dict[str, int], int]:
    source = payload["sources"]["p5_sensitivity"]
    sensitivity_id = _store_fixture_extract(
        store,
        fixture_path,
        product=Product.P5,
        url=source["url"],
        member_name=source["member"],
        source_table="P5MIN_PRICESENSITIVITIES",
        table_version=int(source["info_identity"][2]),
        row_count=len(payload["vintages"]),
    )
    daily = payload["sources"]["p5_base_publication_crosscheck"]
    base_ids: dict[str, int] = {}
    for vintage in payload["vintages"]:
        base = vintage["base"]
        member = base["inner_member"]
        base_ids[member] = _store_source(
            store,
            fixture_path,
            product=Product.P5,
            url=daily["url"],
            archive_name=base["outer_member"],
            member_name=member,
            source_table="P5MIN_REGIONSOLUTION",
            table_version=int(daily["inner_info_identity"][2]),
            sha256=base["inner_csv_sha256"],
            row_count=1,
            historical_available_at=_source_datetime(base["control_timestamp_source"]),
            availability_basis=AvailabilityBasis.PUBLICATION_TIMESTAMP,
        )
    mapping = payload["scenario_mapping"]
    mapping_id = _store_fixture_extract(
        store,
        fixture_path,
        product=Product.P5,
        url=mapping["url"],
        member_name=mapping["member"],
        source_table="P5MIN_SCENARIODEMAND",
        table_version=int(mapping["info"][2]),
        row_count=len(mapping["selected_rows"]),
    )
    _store_fixture_extract(
        store,
        fixture_path,
        product=Product.P5,
        url=mapping["tracker_url"],
        member_name=mapping["tracker_member"],
        source_table="P5MIN_SCENARIODEMANDTRK",
        table_version=int(mapping["tracker_info"][2]),
        row_count=1,
    )
    return sensitivity_id, base_ids, mapping_id


def _p30_sources(
    store: SQLiteStore, fixture_path: Path, payload: dict[str, Any]
) -> tuple[int, int, dict[str, int], int]:
    price = payload["sources"]["price"]
    price_id = _store_fixture_extract(
        store,
        fixture_path,
        product=Product.P30,
        url=price["url"],
        member_name=price["member"],
        source_table="PREDISPATCHPRICE",
        table_version=int(price["info"][2]),
        row_count=len(payload["vintages"]),
    )
    region = payload["sources"]["region"]
    region_id = _store_fixture_extract(
        store,
        fixture_path,
        product=Product.P30,
        url=region["url"],
        member_name=region["member"],
        source_table="PREDISPATCHREGIONSUM",
        table_version=int(region["info"][2]),
        row_count=len(payload["vintages"]),
    )
    sensitivity = payload["sources"]["sensitivity"]
    columns = payload["vintage_columns"]
    sensitivity_ids: dict[str, int] = {}
    for values in payload["vintages"]:
        row = dict(zip(columns, values, strict=True))
        member = row["sensitivity_inner_member"]
        sensitivity_ids[member] = _store_source(
            store,
            fixture_path,
            product=Product.P30,
            url=sensitivity["url"],
            archive_name=row["sensitivity_outer_member"],
            member_name=member,
            source_table="PREDISPATCHPRICESENSITIVITIES",
            table_version=int(sensitivity["info"][2]),
            sha256=row["sensitivity_inner_csv_sha256"],
            row_count=1,
            historical_available_at=parse_nem_datetime(row["available_at"]),
            availability_basis=AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP,
        )
    mapping = payload["scenario_mapping"]
    mapping_id = _store_fixture_extract(
        store,
        fixture_path,
        product=Product.P30,
        url=mapping["url"],
        member_name=mapping["member"],
        source_table="PREDISPATCHSCENARIODEMAND",
        table_version=int(mapping["info"][2]),
        row_count=len(mapping["selected_rows"]),
    )
    _store_fixture_extract(
        store,
        fixture_path,
        product=Product.P30,
        url=mapping["tracker_url"],
        member_name=mapping["tracker_member"],
        source_table="PREDISPATCHSCENARIODEMANDTRK",
        table_version=int(mapping["tracker_info"][2]),
        row_count=1,
    )
    return price_id, region_id, sensitivity_ids, mapping_id


def _persist_mapping(
    store: SQLiteStore,
    payload: dict[str, Any],
    product: Product,
    source_id: int,
) -> tuple[str, dict[str, float]]:
    mapping = payload["scenario_mapping"]
    tracker = mapping["tracker_selected_row"]
    effective_from = _source_datetime(tracker[1])
    version = f"{tracker[1]}|{tracker[2]}"
    shocks = {str(row[1]): float(row[2]) for row in mapping["selected_rows"]}
    for source_row, scenario, delta in mapping["selected_rows"]:
        store.upsert_scenario_offset(
            ScenarioOffset(
                product=product,
                effective_version=version,
                effective_from=effective_from,
                effective_to=None,
                scenario_id=str(scenario),
                region_id=payload["region_id"],
                delta_mw=float(delta),
                source_id=source_id,
                source_member=mapping["member"],
                source_row=int(source_row),
            )
        )
    return version, shocks


def _p5_native_curves(
    payload: dict[str, Any], sensitivity_id: int, base_ids: dict[str, int]
) -> tuple[NativeCurve, ...]:
    target = parse_nem_datetime(payload["target_datetime"])
    source_member = payload["sources"]["p5_sensitivity"]["member"]
    mapping = payload["scenario_mapping"]
    shocks = {key: float(value) for key, value in mapping["scenario_delta_mw"].items()}
    mapping_version = f"{mapping['effective_date']}|{mapping['version_datetime']}"
    curves: list[NativeCurve] = []
    for vintage in payload["vintages"]:
        values = vintage["base"]
        sensitivity = vintage["sensitivity"]
        run_timestamp = parse_nem_datetime(vintage["run_datetime"])
        run_id = f"P5:{run_timestamp:%Y%m%d%H%M}"
        base = BaseRegionalRecord(
            product=Product.P5,
            run_id=run_id,
            run_timestamp=run_timestamp,
            target_datetime=target,
            region_id=values["region_id"],
            intervention=int(values["intervention"]),
            total_demand_mw=float(values["total_demand_mw"]),
            dispatchable_load_mw=float(values["dispatchable_load_mw"]),
            base_rrp_per_mwh=float(values["base_rrp"]),
            source_id=base_ids[values["inner_member"]],
            source_member=values["inner_member"],
            source_row=int(values["source_row"]),
        )
        available_at = parse_nem_datetime(vintage["available_at"])
        rows = tuple(
            SensitivityPriceRecord(
                product=Product.P5,
                run_id=run_id,
                run_timestamp=run_timestamp,
                target_datetime=target,
                region_id=sensitivity["region_id"],
                intervention=int(sensitivity["intervention"]),
                scenario_id=scenario,
                mapping_version=mapping_version,
                scenario_rrp_per_mwh=float(price),
                available_at=available_at,
                availability_basis=AvailabilityBasis.LASTCHANGED_PROXY,
                source_id=sensitivity_id,
                source_member=source_member,
                source_row=int(sensitivity["source_row"]),
                source_column=f"RRP{scenario}",
            )
            for scenario, price in sensitivity["scenario_prices"].items()
        )
        curve = construct_native_curve(
            vintage_id=None, base=base, sensitivities=rows, scenario_shocks=shocks
        )
        if curve.base_requirement_mw is None or not isclose(
            curve.base_requirement_mw, float(values["base_requirement_mw"]), abs_tol=1e-9
        ):
            raise AssertionError("P5 checked base requirement does not reconcile")
        curves.append(curve)
    return tuple(curves)


def _p30_run_timestamp(sequence_number: str) -> datetime:
    run_day = date.fromisoformat(
        f"{sequence_number[:4]}-{sequence_number[4:6]}-{sequence_number[6:8]}"
    )
    return nem_datetime(run_day, time(4)) + timedelta(minutes=30 * (int(sequence_number[8:]) - 1))


def _p30_native_curves(
    payload: dict[str, Any],
    price_id: int,
    region_id: int,
    sensitivity_ids: dict[str, int],
    mapping_version: str,
    shocks: dict[str, float],
) -> tuple[NativeCurve, ...]:
    target = parse_nem_datetime(payload["target_datetime"])
    columns = payload["vintage_columns"]
    price_member = payload["sources"]["price"]["member"]
    region_member = payload["sources"]["region"]["member"]
    curves: list[NativeCurve] = []
    for values in payload["vintages"]:
        row = dict(zip(columns, values, strict=True))
        run_timestamp = _p30_run_timestamp(row["predispatch_seqno"])
        run_id = f"{row['predispatch_seqno']}:RUNNO=1"
        available_at = parse_nem_datetime(row["available_at"])
        base = BaseRegionalRecord(
            product=Product.P30,
            run_id=run_id,
            run_timestamp=run_timestamp,
            target_datetime=target,
            region_id=payload["region_id"],
            intervention=int(payload["natural_key_constants"]["intervention"]),
            total_demand_mw=float(row["total_demand_mw"]),
            dispatchable_load_mw=float(row["dispatchable_load_mw"]),
            base_rrp_per_mwh=float(row["base_rrp"]),
            source_id=region_id,
            source_member=region_member,
            source_row=int(row["region_source_row"]),
            rrp_source_id=price_id,
            rrp_source_member=price_member,
            rrp_source_row=int(row["price_source_row"]),
        )
        sensitivity_id = sensitivity_ids[row["sensitivity_inner_member"]]
        sensitivity_rows = tuple(
            SensitivityPriceRecord(
                product=Product.P30,
                run_id=run_id,
                run_timestamp=run_timestamp,
                target_datetime=target,
                region_id=payload["region_id"],
                intervention=int(payload["natural_key_constants"]["intervention"]),
                scenario_id=scenario,
                mapping_version=mapping_version,
                scenario_rrp_per_mwh=float(row[f"rrpeep{scenario}"]),
                available_at=available_at,
                availability_basis=AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP,
                source_id=sensitivity_id,
                source_member=row["sensitivity_inner_member"],
                source_row=int(row["sensitivity_source_row"]),
                source_column=f"RRPEEP{scenario}",
            )
            for scenario in shocks
        )
        curve = construct_native_curve(
            vintage_id=None,
            base=base,
            sensitivities=sensitivity_rows,
            scenario_shocks=shocks,
        )
        if curve.base_requirement_mw is None or not isclose(
            curve.base_requirement_mw, float(row["base_requirement_mw"]), abs_tol=1e-9
        ):
            raise AssertionError("P30 checked base requirement does not reconcile")
        curves.append(curve)
    return tuple(curves)


def _persist_checked_1230(database_path: Path, fixture_directory: Path) -> Checked1230Database:
    p5_path = fixture_directory / "p5_official_rows.json"
    p30_path = fixture_directory / "p30_official_rows.json"
    p5_payload, p30_payload = _load_json(p5_path), _load_json(p30_path)
    store = SQLiteStore(database_path)
    store.initialize()
    p5_sensitivity, p5_bases, p5_mapping_source = _p5_sources(store, p5_path, p5_payload)
    p30_price, p30_region, p30_sensitivities, p30_mapping_source = _p30_sources(
        store, p30_path, p30_payload
    )
    p5_version, p5_shocks = _persist_mapping(store, p5_payload, Product.P5, p5_mapping_source)
    p30_version, p30_shocks = _persist_mapping(store, p30_payload, Product.P30, p30_mapping_source)
    p5_curves = _p5_native_curves(p5_payload, p5_sensitivity, p5_bases)
    p30_curves = _p30_native_curves(
        p30_payload,
        p30_price,
        p30_region,
        p30_sensitivities,
        p30_version,
        p30_shocks,
    )
    p5_ids = store.upsert_native_curves(p5_curves)
    p30_ids = store.upsert_native_curves(p30_curves)
    loaded_p5 = {item: store.load_native_curve(item) for item in p5_ids}
    loaded_p30 = {item: store.load_native_curve(item) for item in p30_ids}
    target = parse_nem_datetime(p5_payload["target_datetime"])
    p5_available = tuple(
        VintageAvailability(
            vintage_id=vintage_id,
            product=Product.P5,
            target_datetime=target,
            available_at=curve.available_at,
            natural_key=curve.run_id,
            content_fingerprint=vintage["sensitivity"]["raw_row_sha256"],
        )
        for vintage_id, curve, vintage in zip(
            p5_ids, p5_curves, p5_payload["vintages"], strict=True
        )
    )
    columns = p30_payload["vintage_columns"]
    p30_rows = tuple(dict(zip(columns, values, strict=True)) for values in p30_payload["vintages"])
    p30_available = tuple(
        VintageAvailability(
            vintage_id=vintage_id,
            product=Product.P30,
            target_datetime=target,
            available_at=curve.available_at,
            natural_key=curve.run_id,
            content_fingerprint=row["sensitivity_inner_csv_sha256"],
        )
        for vintage_id, curve, row in zip(p30_ids, p30_curves, p30_rows, strict=True)
    )
    references = build_asof_references(target, p5_available, p30_available)
    state_ids = store.upsert_asof_states(
        AsofStateWrite(
            target_datetime=reference.target_datetime,
            as_of_datetime=reference.as_of_datetime,
            latest_p5_vintage_id=reference.p5_vintage_id,
            latest_p30_vintage_id=reference.p30_vintage_id,
            native_target_compatible=reference.native_p30_compatible,
            availability_status=reference.availability_status,
        )
        for reference in references
    )
    writes: list[DerivedCurveWrite] = []
    for state_id, reference in zip(state_ids, references, strict=True):
        calculation = calculate_composite(
            loaded_p5.get(reference.p5_vintage_id),
            loaded_p30.get(reference.p30_vintage_id),
            target_datetime=target,
            as_of_datetime=reference.as_of_datetime,
        )
        writes.append(
            DerivedCurveWrite(
                asof_state_id=state_id,
                curve=calculation.curve,
                gap_minus_200=calculation.gap_minus_200,
                gap_plus_200=calculation.gap_plus_200,
                created_at=FIXTURE_RETRIEVED_AT,
            )
        )
    store.upsert_derived_curves(writes)
    return Checked1230Database(
        store=store,
        service=CurveService(store),
        target=target,
        as_of_states=tuple(reference.as_of_datetime for reference in references),
        p5_vintage_ids=p5_ids,
        p30_vintage_ids=p30_ids,
        p5_mapping_version=p5_version,
        p30_mapping_version=p30_version,
        p5_shocks=tuple(p5_shocks.items()),
        p30_shocks=tuple(p30_shocks.items()),
    )


@pytest.fixture(scope="session")
def checked_1230_database(tmp_path_factory: pytest.TempPathFactory) -> Checked1230Database:
    fixture_directory = Path(__file__).parent / "fixtures" / "checked_1230"
    return _persist_checked_1230(
        tmp_path_factory.mktemp("checked_1230") / "checked.sqlite3", fixture_directory
    )


@pytest.fixture(scope="session")
def checked_1230_service(checked_1230_database: Checked1230Database) -> CurveService:
    return checked_1230_database.service


@pytest.fixture
def non_half_hour_database(tmp_path: Path) -> NonHalfHourDatabase:
    """Create one explicit test-only P5 state for the native 12:35 rule."""
    store = SQLiteStore(tmp_path / "non-half-hour.sqlite3")
    store.initialize()
    target = parse_nem_datetime("2026-01-10 12:35:00")
    as_of = parse_nem_datetime("2026-01-10 12:30:00")
    available = parse_nem_datetime("2026-01-10 12:29:00")
    member = "TEST_P5MIN_PRICESENSITIVITIES_1235.CSV"
    source_id = _store_source(
        store,
        tmp_path / "non-half-hour-source.csv",
        product=Product.P5,
        url="fixture://tests/non-half-hour-source.csv",
        archive_name="non-half-hour-source.csv",
        member_name=member,
        source_table="P5MIN_PRICESENSITIVITIES",
        table_version=1,
        sha256="f" * 64,
        row_count=4,
        historical_available_at=available,
        availability_basis=AvailabilityBasis.LASTCHANGED_PROXY,
    )
    run_timestamp = parse_nem_datetime("2026-01-10 12:30:00")
    base = BaseRegionalRecord(
        product=Product.P5,
        run_id="TEST:P5:1235",
        run_timestamp=run_timestamp,
        target_datetime=target,
        region_id="NSW1",
        intervention=0,
        total_demand_mw=8300.0,
        dispatchable_load_mw=700.0,
        base_rrp_per_mwh=20.0,
        source_id=source_id,
        source_member=member,
        source_row=1,
    )
    shocks = {"1": 200.0, "2": -200.0, "3": 350.0}
    prices = {"1": 30.0, "2": 10.0, "3": 35.0}
    curve = construct_native_curve(
        vintage_id=None,
        base=base,
        sensitivities=tuple(
            SensitivityPriceRecord(
                product=Product.P5,
                run_id=base.run_id,
                run_timestamp=run_timestamp,
                target_datetime=target,
                region_id="NSW1",
                intervention=0,
                scenario_id=scenario,
                mapping_version="TEST",
                scenario_rrp_per_mwh=price,
                available_at=available,
                availability_basis=AvailabilityBasis.LASTCHANGED_PROXY,
                source_id=source_id,
                source_member=member,
                source_row=index,
                source_column=f"RRP{scenario}",
            )
            for index, (scenario, price) in enumerate(prices.items(), start=2)
        ),
        scenario_shocks=shocks,
    )
    vintage_id = store.upsert_native_curve(curve)
    loaded = store.load_native_curve(vintage_id)
    state_id = store.upsert_asof_state(
        target_datetime=target,
        as_of_datetime=as_of,
        latest_p5_vintage_id=vintage_id,
        latest_p30_vintage_id=None,
        native_target_compatible=False,
        availability_status=CurveAvailabilityStatus.AVAILABLE,
    )
    calculation = calculate_composite(loaded, None, target_datetime=target, as_of_datetime=as_of)
    store.upsert_derived_curve(
        state_id,
        calculation.curve,
        gap_minus_200=calculation.gap_minus_200,
        gap_plus_200=calculation.gap_plus_200,
        created_at=FIXTURE_RETRIEVED_AT,
    )
    return NonHalfHourDatabase(store, CurveService(store), target, as_of)
