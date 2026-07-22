"""Canonical, provenance-preserving projection of streamed AEMO records."""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from nem_curve_explorer.aemo.parse import (
    AemoParseError,
    ParsedAemoRecord,
    iter_archive_records,
    parse_optional_float,
    parse_source_datetime,
)
from nem_curve_explorer.config import NEM_TIMEZONE, ensure_nem_datetime, nem_datetime
from nem_curve_explorer.models import AvailabilityBasis, Product, SourceArtifact


@dataclass(frozen=True, slots=True)
class MemberStatistics:
    member_name: str
    source_table: str
    table_version: int
    record_count: int


@dataclass(frozen=True, slots=True)
class SourcePointer:
    archive_name: str
    member_name: str
    row_number: int
    column_name: str


@dataclass(frozen=True, slots=True)
class RawScenarioComponent:
    product: Product
    effective_from: datetime
    effective_version: str
    scenario_id: str
    region_id: str
    delta_mw: float | None
    source: SourcePointer


@dataclass(frozen=True, slots=True)
class RawScenarioTracking:
    product: Product
    effective_from: datetime
    effective_version: str
    source: SourcePointer


@dataclass(frozen=True, slots=True)
class CanonicalScenarioPrice:
    scenario_id: str
    price_per_mwh: float | None
    source: SourcePointer


@dataclass(frozen=True, slots=True)
class CanonicalSensitivity:
    product: Product
    run_id: str
    run_timestamp: datetime
    target_datetime: datetime
    region_id: str
    intervention: int
    period_id: str | None
    available_at: datetime
    availability_basis: AvailabilityBasis
    scenario_prices: tuple[CanonicalScenarioPrice, ...]


@dataclass(frozen=True, slots=True)
class CanonicalRegionalBase:
    product: Product
    run_id: str
    run_timestamp: datetime
    target_datetime: datetime
    region_id: str
    intervention: int
    period_id: str | None
    total_demand_mw: float | None
    dispatchable_load_mw: float | None
    base_rrp_per_mwh: float | None
    requirement_source: SourcePointer
    rrp_source: SourcePointer


@dataclass(frozen=True, slots=True)
class PartialP30Base:
    run_id: str
    run_timestamp: datetime
    target_datetime: datetime
    region_id: str
    intervention: int
    period_id: str
    total_demand_mw: float | None
    dispatchable_load_mw: float | None
    base_rrp_per_mwh: float | None
    source: SourcePointer


@dataclass(frozen=True, slots=True)
class CanonicalArtifactScan:
    artifact: SourceArtifact
    members: tuple[MemberStatistics, ...]
    source_record_count: int
    intervention_rejection_count: int
    numeric_messages: tuple[str, ...]
    scenario_components: tuple[RawScenarioComponent, ...]
    scenario_tracking: tuple[RawScenarioTracking, ...]
    sensitivities: tuple[CanonicalSensitivity, ...]
    p5_bases: tuple[CanonicalRegionalBase, ...]
    p30_price_bases: tuple[PartialP30Base, ...]
    p30_region_bases: tuple[PartialP30Base, ...]


_P30_PUBLICATION_PATTERN = re.compile(
    r"PUBLIC_PREDISPATCH_SENSITIVITIES_(\d{14})(?:_\d+)?\.zip", re.IGNORECASE
)


def _source(record: ParsedAemoRecord, column: str) -> SourcePointer:
    return SourcePointer(
        archive_name=record.source_archive,
        member_name=record.source_member,
        row_number=record.source_row,
        column_name=column,
    )


def _int(record: ParsedAemoRecord, field: str, default: int = 0) -> int:
    value = record.get(field)
    if value is None or not value.strip():
        return default
    try:
        return int(value)
    except ValueError as exc:
        raise AemoParseError(
            f"{record.source_member}:{record.source_row} invalid integer {field}={value!r}"
        ) from exc


def _float(
    record: ParsedAemoRecord,
    field: str,
    messages: list[str],
) -> float | None:
    try:
        return parse_optional_float(record.get(field), field=field, record=record)
    except AemoParseError as exc:
        messages.append(str(exc))
        return None


def _mapping_version(record: ParsedAemoRecord, product: Product) -> tuple[datetime, str]:
    effective = parse_source_datetime(
        record.canonical("EFFECTIVE_FROM", required=True),
        field="EFFECTIVE_FROM",
        record=record,
    )
    source_version = record.canonical("EFFECTIVE_VERSION", required=True)
    if product is Product.P5:
        version = str(source_version)
    else:
        version = f"{effective.isoformat()}#v{source_version}"
    return effective, version


def _publication_from_member(record: ParsedAemoRecord) -> datetime:
    publication = p30_member_publication(record.source_member)
    if publication is None:
        raise AemoParseError(
            f"P30 source member lacks retained publication timestamp: {record.source_member}"
        )
    return publication


def p30_member_publication(member_name: str) -> datetime | None:
    match = _P30_PUBLICATION_PATTERN.search(member_name)
    if match is None:
        return None
    return datetime.strptime(match.group(1), "%Y%m%d%H%M%S").replace(tzinfo=NEM_TIMEZONE)


def _p30_run_id(record: ParsedAemoRecord) -> str:
    sequence = record.get("PREDISPATCHSEQNO")
    run_number = record.get("RUNNO")
    if not sequence or not run_number:
        raise AemoParseError(
            f"{record.source_member}:{record.source_row} lacks PREDISPATCHSEQNO/RUNNO"
        )
    return f"{sequence}:{run_number}"


def predispatch_run_timestamp(sequence_number: str) -> datetime:
    """Decode the retained PREDISPATCHSEQNO trading-day run timestamp.

    Sequence 1 is 04:00 NEM time and sequence 48 is 03:30 on the following
    calendar day.  This is the native case timestamp; it is deliberately not
    replaced by LASTCHANGED or the later archive publication timestamp.
    """
    if re.fullmatch(r"\d{10}", sequence_number) is None:
        raise AemoParseError(f"invalid PREDISPATCHSEQNO {sequence_number!r}")
    try:
        trading_day = date(
            int(sequence_number[:4]),
            int(sequence_number[4:6]),
            int(sequence_number[6:8]),
        )
    except ValueError as exc:
        raise AemoParseError(f"invalid PREDISPATCHSEQNO {sequence_number!r}") from exc
    sequence = int(sequence_number[8:])
    if not 1 <= sequence <= 48:
        raise AemoParseError(f"invalid PREDISPATCHSEQNO run index {sequence}")
    return nem_datetime(trading_day, time(4)) + timedelta(minutes=30 * (sequence - 1))


def _p30_run_timestamp(record: ParsedAemoRecord) -> datetime:
    sequence = record.get("PREDISPATCHSEQNO")
    if sequence is None:
        raise AemoParseError(f"{record.source_member}:{record.source_row} lacks PREDISPATCHSEQNO")
    return predispatch_run_timestamp(sequence)


def _period_id(record: ParsedAemoRecord) -> str:
    value = record.get("PERIODID")
    if value is None or not value.strip():
        raise AemoParseError(f"{record.source_member}:{record.source_row} lacks required PERIODID")
    try:
        return str(int(value))
    except ValueError as exc:
        raise AemoParseError(
            f"{record.source_member}:{record.source_row} invalid PERIODID {value!r}"
        ) from exc


def _scenario_prices(
    record: ParsedAemoRecord,
    *,
    prefix: str,
    messages: list[str],
) -> tuple[CanonicalScenarioPrice, ...]:
    result: list[CanonicalScenarioPrice] = []
    for scenario in range(1, 44):
        column = f"{prefix}{scenario}"
        if record.get(column) is None:
            continue
        result.append(
            CanonicalScenarioPrice(
                scenario_id=str(scenario),
                price_per_mwh=_float(record, column, messages),
                source=_source(record, column),
            )
        )
    return tuple(result)


def _p5_sensitivity(record: ParsedAemoRecord, messages: list[str]) -> CanonicalSensitivity:
    run = parse_source_datetime(record.get("RUN_DATETIME"), field="RUN_DATETIME", record=record)
    target = parse_source_datetime(
        record.get("INTERVAL_DATETIME"), field="INTERVAL_DATETIME", record=record
    )
    available = parse_source_datetime(
        record.canonical("LASTCHANGED", required=True), field="LASTCHANGED", record=record
    )
    return CanonicalSensitivity(
        product=Product.P5,
        run_id=run.strftime("%Y-%m-%d %H:%M:%S"),
        run_timestamp=run,
        target_datetime=target,
        region_id=str(record.canonical("REGIONID", required=True)),
        intervention=_int(record, "INTERVENTION"),
        period_id=None,
        available_at=available,
        availability_basis=AvailabilityBasis.LASTCHANGED_PROXY,
        scenario_prices=_scenario_prices(record, prefix="RRP", messages=messages),
    )


def _p30_sensitivity(record: ParsedAemoRecord, messages: list[str]) -> CanonicalSensitivity:
    available = _publication_from_member(record)
    target = parse_source_datetime(record.get("DATETIME"), field="DATETIME", record=record)
    return CanonicalSensitivity(
        product=Product.P30,
        run_id=_p30_run_id(record),
        run_timestamp=_p30_run_timestamp(record),
        target_datetime=target,
        region_id=str(record.canonical("REGIONID", required=True)),
        intervention=_int(record, "INTERVENTION"),
        period_id=_period_id(record),
        available_at=available,
        availability_basis=AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP,
        scenario_prices=_scenario_prices(record, prefix="RRPEEP", messages=messages),
    )


def _p5_base(record: ParsedAemoRecord, messages: list[str]) -> CanonicalRegionalBase:
    run = parse_source_datetime(record.get("RUN_DATETIME"), field="RUN_DATETIME", record=record)
    target = parse_source_datetime(
        record.get("INTERVAL_DATETIME"), field="INTERVAL_DATETIME", record=record
    )
    return CanonicalRegionalBase(
        product=Product.P5,
        run_id=run.strftime("%Y-%m-%d %H:%M:%S"),
        run_timestamp=run,
        target_datetime=target,
        region_id=str(record.canonical("REGIONID", required=True)),
        intervention=_int(record, "INTERVENTION"),
        period_id=None,
        total_demand_mw=_float(record, "TOTALDEMAND", messages),
        dispatchable_load_mw=_float(record, "DISPATCHABLELOAD", messages),
        base_rrp_per_mwh=_float(record, "RRP", messages),
        requirement_source=_source(record, "TOTALDEMAND+DISPATCHABLELOAD"),
        rrp_source=_source(record, "RRP"),
    )


def _partial_p30(
    record: ParsedAemoRecord,
    messages: list[str],
    *,
    include_requirement: bool,
) -> PartialP30Base:
    target = parse_source_datetime(record.get("DATETIME"), field="DATETIME", record=record)
    return PartialP30Base(
        run_id=_p30_run_id(record),
        run_timestamp=_p30_run_timestamp(record),
        target_datetime=target,
        region_id=str(record.canonical("REGIONID", required=True)),
        intervention=_int(record, "INTERVENTION"),
        period_id=_period_id(record),
        total_demand_mw=(_float(record, "TOTALDEMAND", messages) if include_requirement else None),
        dispatchable_load_mw=(
            _float(record, "DISPATCHABLELOAD", messages) if include_requirement else None
        ),
        base_rrp_per_mwh=(None if include_requirement else _float(record, "RRP", messages)),
        source=_source(record, "TOTALDEMAND+DISPATCHABLELOAD" if include_requirement else "RRP"),
    )


def scan_artifact(
    artifact: SourceArtifact,
    *,
    targets: frozenset[datetime],
    region_id: str,
) -> CanonicalArtifactScan:
    """Stream one archive and retain only the selected region/day curve rows.

    Scenario mapping components for every region remain in the bounded scan so
    own-region selection can reject multi-region shocks without guessing.
    """
    normalised_targets = frozenset(ensure_nem_datetime(target) for target in targets)
    member_counts: dict[tuple[str, str, int], int] = defaultdict(int)
    components: list[RawScenarioComponent] = []
    tracking: list[RawScenarioTracking] = []
    sensitivities: list[CanonicalSensitivity] = []
    p5_bases: list[CanonicalRegionalBase] = []
    p30_prices: list[PartialP30Base] = []
    p30_regions: list[PartialP30Base] = []
    numeric_messages: list[str] = []
    source_record_count = 0
    intervention_rejections = 0
    allowed = frozenset({artifact.source_table})
    for record in iter_archive_records(
        Path(artifact.local_path), allowed_tables=allowed, non_intervention_only=False
    ):
        source_record_count += 1
        member_counts[(record.source_member, record.table_name, record.table_version)] += 1
        intervention = _int(record, "INTERVENTION")
        if intervention != 0:
            intervention_rejections += 1
            continue
        if record.table_name in {
            "P5MIN_SCENARIODEMAND",
            "PREDISPATCHSCENARIODEMAND",
        }:
            product = Product.P5 if record.table_name.startswith("P5MIN") else Product.P30
            effective, version = _mapping_version(record, product)
            components.append(
                RawScenarioComponent(
                    product=product,
                    effective_from=effective,
                    effective_version=version,
                    scenario_id=str(record.canonical("SCENARIOID", required=True)),
                    region_id=str(record.canonical("REGIONID", required=True)),
                    delta_mw=_float(record, "DELTAMW", numeric_messages),
                    source=_source(record, "DELTAMW"),
                )
            )
            continue
        if record.table_name in {
            "P5MIN_SCENARIODEMANDTRK",
            "PREDISPATCHSCENARIODEMANDTRK",
        }:
            product = Product.P5 if record.table_name.startswith("P5MIN") else Product.P30
            effective, version = _mapping_version(record, product)
            tracking.append(
                RawScenarioTracking(
                    product=product,
                    effective_from=effective,
                    effective_version=version,
                    source=_source(record, "EFFECTIVE_VERSION"),
                )
            )
            continue

        record_region = record.canonical("REGIONID")
        if record_region != region_id:
            continue
        if record.table_name == "P5MIN_PRICESENSITIVITIES":
            item = _p5_sensitivity(record, numeric_messages)
            if item.target_datetime in normalised_targets:
                sensitivities.append(item)
        elif record.table_name == "PREDISPATCHPRICESENSITIVITIES":
            item = _p30_sensitivity(record, numeric_messages)
            if item.target_datetime in normalised_targets:
                sensitivities.append(item)
        elif record.table_name == "P5MIN_REGIONSOLUTION":
            item = _p5_base(record, numeric_messages)
            if item.target_datetime in normalised_targets:
                p5_bases.append(item)
        elif record.table_name == "PREDISPATCHPRICE":
            item = _partial_p30(record, numeric_messages, include_requirement=False)
            if item.target_datetime in normalised_targets:
                p30_prices.append(item)
        elif record.table_name == "PREDISPATCHREGIONSUM":
            item = _partial_p30(record, numeric_messages, include_requirement=True)
            if item.target_datetime in normalised_targets:
                p30_regions.append(item)
    members = tuple(
        MemberStatistics(member, table, version, count)
        for (member, table, version), count in sorted(member_counts.items())
    )
    return CanonicalArtifactScan(
        artifact=artifact,
        members=members,
        source_record_count=source_record_count,
        intervention_rejection_count=intervention_rejections,
        numeric_messages=tuple(numeric_messages),
        scenario_components=tuple(components),
        scenario_tracking=tuple(tracking),
        sensitivities=tuple(sensitivities),
        p5_bases=tuple(p5_bases),
        p30_price_bases=tuple(p30_prices),
        p30_region_bases=tuple(p30_regions),
    )
