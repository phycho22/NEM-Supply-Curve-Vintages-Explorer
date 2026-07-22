from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, replace
from datetime import date, timedelta
from pathlib import Path

import pytest

from nem_curve_explorer.config import parse_nem_datetime
from nem_curve_explorer.models import (
    AvailabilityBasis,
    BuildResult,
    BuildStatus,
    CurveAvailabilityStatus,
    CurveQualityStatus,
    DerivedCurve,
    DerivedCurvePoint,
    FusionStatus,
    NativeCurve,
    NativeCurvePoint,
    NativePointReference,
    PointOrigin,
    Product,
    ScenarioOffset,
    SourceArtifact,
    SourceMember,
)
from nem_curve_explorer.storage.sqlite_store import (
    SCHEMA_VERSION,
    AsofStateWrite,
    DerivedCurveWrite,
    SQLiteStore,
    StorageConflictError,
)


def _source_member(
    tmp_path: Path,
    *,
    product: Product,
    suffix: str,
    checksum_character: str,
) -> SourceMember:
    available = parse_nem_datetime("2026-01-10 11:00")
    table = "P5MIN_PRICESENSITIVITIES" if product is Product.P5 else "PREDISPATCHPRICE"
    artifact = SourceArtifact(
        url=f"https://nemweb.com.au/{suffix}.zip",
        archive_name=f"{suffix}.zip",
        local_path=tmp_path / f"{suffix}.zip",
        product=product,
        source_table=table,
        historical_available_at=available,
        availability_basis=(
            AvailabilityBasis.LASTCHANGED_PROXY
            if product is Product.P5
            else AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP
        ),
        size=123,
        sha256=checksum_character * 64,
        retrieved_at=parse_nem_datetime("2026-07-21 09:00"),
    )
    return SourceMember(
        source_id=None,
        artifact=artifact,
        member_name=f"PUBLIC_DVD_{table}_000000010000.CSV",
        source_table=table,
        table_version=1,
        row_count=10,
    )


def _native_curve(
    *,
    product: Product,
    source_id: int,
    target_text: str = "2026-01-10 12:30",
    available_text: str = "2026-01-10 12:00",
    run_id: str | None = None,
    price_shift: float = 0.0,
) -> NativeCurve:
    target = parse_nem_datetime(target_text)
    available = parse_nem_datetime(available_text)
    identifier = run_id or f"{product.value}-{available:%H%M%S}"
    origin = PointOrigin.P5_DIRECT if product is Product.P5 else PointOrigin.P30_DIRECT
    base_requirement = 9000.0 if product is Product.P5 else 8950.0
    base_rrp = 20.0 if product is Product.P5 else 12.0
    source_table = "P5MIN_PRICESENSITIVITIES" if product is Product.P5 else "PREDISPATCHPRICE"
    source_member = f"PUBLIC_DVD_{source_table}_000000010000.CSV"
    points = tuple(
        NativeCurvePoint(
            point_id=None,
            vintage_id=None,
            scenario_id=None if shock == 0.0 else f"S{index}",
            shock_mw=shock,
            absolute_requirement_mw=base_requirement + shock,
            price_per_mwh=base_rrp + price_shift + change,
            relative_price_per_mwh=price_shift + change,
            is_base=shock == 0.0,
            origin=origin,
            quality_status=CurveQualityStatus.VALID,
            source_id=source_id,
            source_member=source_member,
            source_row=index + 1,
            source_column="RRP",
            source_point_key=f"{product.value}:{identifier}:{target.isoformat()}:{shock}",
        )
        for index, (shock, change) in enumerate(((-200.0, -5.0), (0.0, 0.0), (200.0, 8.0)))
    )
    return NativeCurve(
        vintage_id=None,
        product=product,
        target_datetime=target,
        available_at=available,
        availability_basis=(
            AvailabilityBasis.LASTCHANGED_PROXY
            if product is Product.P5
            else AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP
        ),
        run_id=identifier,
        run_timestamp=available - timedelta(minutes=2),
        region_id="NSW1",
        intervention=0,
        base_requirement_mw=base_requirement,
        base_rrp_per_mwh=base_rrp,
        points=points,
        quality_status=CurveQualityStatus.VALID,
        unavailable_reason=None,
        base_source_id=source_id,
        sensitivity_source_id=source_id,
        timing_warning=(
            "P5 availability uses LASTCHANGED proxy" if product is Product.P5 else None
        ),
    )


@pytest.fixture
def store(tmp_path: Path) -> SQLiteStore:
    result = SQLiteStore(tmp_path / "processed" / "curves.sqlite3")
    result.initialize()
    return result


def test_schema_enables_foreign_keys_wal_and_integrity(store: SQLiteStore) -> None:
    assert store.schema_version() == SCHEMA_VERSION == "2"
    with store.connection() as connection:
        assert connection.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert connection.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO curve_point ("
                "vintage_id, delta_mw, absolute_requirement_mw, scenario_rrp_per_mwh, "
                "relative_price_per_mwh, is_base, point_origin, quality_status, "
                "source_member, source_row, source_column, source_point_key"
                ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (999, 0.0, 1.0, 1.0, 0.0, 1, "P5_DIRECT", "VALID", "x", 1, "RRP", "x"),
            )
    report = store.integrity_report()
    assert report.ok
    assert report.integrity_messages == ("ok",)
    assert report.foreign_key_violations == ()
    assert report.missing_indexes == ()


def test_source_file_is_idempotent_and_changed_content_is_rejected(
    store: SQLiteStore, tmp_path: Path
) -> None:
    member = _source_member(tmp_path, product=Product.P5, suffix="p5", checksum_character="a")
    source_id = store.upsert_source_file(member, parser_version="parser-v1")
    assert store.upsert_source_file(member, parser_version="parser-v1") == source_id
    loaded = store.get_source_file(source_id)
    assert loaded.sha256 == "a" * 64
    assert loaded.availability_basis is AvailabilityBasis.LASTCHANGED_PROXY
    assert loaded.row_count == 10

    changed_artifact = SourceArtifact(
        url=member.artifact.url,
        archive_name=member.artifact.archive_name,
        local_path=member.artifact.local_path,
        product=member.artifact.product,
        source_table=member.artifact.source_table,
        historical_available_at=member.artifact.historical_available_at,
        availability_basis=member.artifact.availability_basis,
        size=member.artifact.size,
        sha256="b" * 64,
        retrieved_at=member.artifact.retrieved_at,
    )
    changed = SourceMember(
        source_id=None,
        artifact=changed_artifact,
        member_name=member.member_name,
        source_table=member.source_table,
        table_version=member.table_version,
        row_count=member.row_count,
    )
    with pytest.raises(StorageConflictError, match="content changed"):
        store.upsert_source_file(changed, parser_version="parser-v1")


def test_scenario_offsets_are_versioned_idempotent_and_provenanced(
    store: SQLiteStore, tmp_path: Path
) -> None:
    source_id = store.upsert_source_file(
        _source_member(tmp_path, product=Product.P5, suffix="mapping", checksum_character="c"),
        parser_version="parser-v1",
    )
    offset = ScenarioOffset(
        product=Product.P5,
        effective_version="20260101-v1",
        effective_from=parse_nem_datetime("2026-01-01 00:00"),
        effective_to=None,
        scenario_id="1",
        region_id="NSW1",
        delta_mw=200.0,
        source_id=source_id,
        source_member=store.get_source_file(source_id).member_name,
        source_row=12,
    )
    offset_id = store.upsert_scenario_offset(offset)
    assert store.upsert_scenario_offset(offset) == offset_id
    assert store.load_scenario_offsets(Product.P5, "20260101-v1") == (offset,)

    conflict = ScenarioOffset(
        product=offset.product,
        effective_version=offset.effective_version,
        effective_from=offset.effective_from,
        effective_to=offset.effective_to,
        scenario_id=offset.scenario_id,
        region_id=offset.region_id,
        delta_mw=-200.0,
        source_id=offset.source_id,
        source_member=offset.source_member,
        source_row=offset.source_row,
    )
    with pytest.raises(StorageConflictError, match="conflicting effective scenario"):
        store.upsert_scenario_offset(conflict)


def test_native_curve_write_is_idempotent_and_strict_selection_has_no_equality_leak(
    store: SQLiteStore, tmp_path: Path
) -> None:
    source_id = store.upsert_source_file(
        _source_member(tmp_path, product=Product.P5, suffix="p5", checksum_character="d"),
        parser_version="parser-v1",
    )
    curve = _native_curve(product=Product.P5, source_id=source_id)
    vintage_id = store.upsert_native_curve(curve)
    assert store.upsert_native_curve(curve) == vintage_id
    assert store.upsert_native_curves((curve, curve)) == (vintage_id, vintage_id)
    loaded = store.load_native_curve(vintage_id)
    assert loaded.vintage_id == vintage_id
    assert loaded.points[0].shock_mw == -200.0
    assert loaded.points[1].is_base
    assert loaded.timing_warning == "P5 availability uses LASTCHANGED proxy"
    assert store.table_counts()["curve_vintage"] == 1
    assert store.table_counts()["curve_point"] == 3

    target = parse_nem_datetime("2026-01-10 12:30")
    publication = parse_nem_datetime("2026-01-10 12:00")
    assert (
        store.select_latest_eligible_vintage(
            product=Product.P5,
            target_datetime=target,
            as_of_datetime=publication,
        )
        is None
    )
    assert (
        store.select_latest_eligible_vintage(
            product=Product.P5,
            target_datetime=target,
            as_of_datetime=publication + timedelta(seconds=1),
        )
        == vintage_id
    )
    with pytest.raises(ValueError, match="strictly before target"):
        store.select_latest_eligible_vintage(
            product=Product.P5,
            target_datetime=target,
            as_of_datetime=target,
        )

    conflict = replace(
        curve,
        available_at=parse_nem_datetime("2026-01-10 12:00:01"),
    )
    with pytest.raises(StorageConflictError, match="conflicting native vintage"):
        store.upsert_native_curve(conflict)


def test_asof_states_reference_one_p30_vintage_without_duplicating_points(
    store: SQLiteStore, tmp_path: Path
) -> None:
    p5_source = store.upsert_source_file(
        _source_member(tmp_path, product=Product.P5, suffix="p5", checksum_character="e"),
        parser_version="parser-v1",
    )
    p30_source = store.upsert_source_file(
        _source_member(tmp_path, product=Product.P30, suffix="p30", checksum_character="f"),
        parser_version="parser-v1",
    )
    p5_id = store.upsert_native_curve(
        _native_curve(product=Product.P5, source_id=p5_source, available_text="2026-01-10 11:40")
    )
    p30_id = store.upsert_native_curve(
        _native_curve(product=Product.P30, source_id=p30_source, available_text="2026-01-10 11:35")
    )
    target = parse_nem_datetime("2026-01-10 12:30")
    first_id = store.upsert_asof_state(
        target_datetime=target,
        as_of_datetime=parse_nem_datetime("2026-01-10 11:45"),
        latest_p5_vintage_id=p5_id,
        latest_p30_vintage_id=p30_id,
    )
    second_id = store.upsert_asof_state(
        target_datetime=target,
        as_of_datetime=parse_nem_datetime("2026-01-10 11:50"),
        latest_p5_vintage_id=p5_id,
        latest_p30_vintage_id=p30_id,
    )
    assert store.upsert_asof_states(
        (
            AsofStateWrite(
                target_datetime=target,
                as_of_datetime=parse_nem_datetime("2026-01-10 11:45"),
                latest_p5_vintage_id=p5_id,
                latest_p30_vintage_id=p30_id,
                native_target_compatible=True,
                availability_status=CurveAvailabilityStatus.AVAILABLE,
            ),
        )
    ) == (first_id,)
    assert first_id != second_id
    assert [state.latest_p30_vintage_id for state in store.asof_states_for_target(target)] == [
        p30_id,
        p30_id,
    ]
    assert store.table_counts()["curve_vintage"] == 2
    assert store.table_counts()["curve_point"] == 6

    with pytest.raises(StorageConflictError, match="available_at < as_of"):
        store.upsert_asof_state(
            target_datetime=target,
            as_of_datetime=parse_nem_datetime("2026-01-10 11:40"),
            latest_p5_vintage_id=p5_id,
            latest_p30_vintage_id=p30_id,
        )
    with pytest.raises(ValueError, match="non-half-hour"):
        store.upsert_asof_state(
            target_datetime=parse_nem_datetime("2026-01-10 12:35"),
            as_of_datetime=parse_nem_datetime("2026-01-10 12:00"),
            latest_p5_vintage_id=None,
            latest_p30_vintage_id=p30_id,
            native_target_compatible=False,
        )


def test_derived_curve_lineage_is_normalized_and_refresh_is_idempotent(
    store: SQLiteStore, tmp_path: Path
) -> None:
    p5_source = store.upsert_source_file(
        _source_member(tmp_path, product=Product.P5, suffix="p5", checksum_character="1"),
        parser_version="parser-v1",
    )
    p30_source = store.upsert_source_file(
        _source_member(tmp_path, product=Product.P30, suffix="p30", checksum_character="2"),
        parser_version="parser-v1",
    )
    p5_id = store.upsert_native_curve(
        _native_curve(product=Product.P5, source_id=p5_source, available_text="2026-01-10 11:40")
    )
    p30_id = store.upsert_native_curve(
        _native_curve(product=Product.P30, source_id=p30_source, available_text="2026-01-10 11:35")
    )
    p5 = store.load_native_curve(p5_id)
    p30 = store.load_native_curve(p30_id)
    state_id = store.upsert_asof_state(
        target_datetime=parse_nem_datetime("2026-01-10 12:30"),
        as_of_datetime=parse_nem_datetime("2026-01-10 11:45"),
        latest_p5_vintage_id=p5_id,
        latest_p30_vintage_id=p30_id,
    )
    point = DerivedCurvePoint(
        point_id=None,
        ordinal=0,
        shock_mw=-100.0,
        absolute_requirement_mw=8900.0,
        absolute_price_per_mwh=17.0,
        relative_price_per_mwh=-3.0,
        origin=PointOrigin.P30_DERIVED_ON_P5_BASE,
        source_p5_vintage_id=p5_id,
        source_p30_vintage_id=p30_id,
        source_points=(
            NativePointReference(p5.points[0].point_id, "P5_LEFT_ANCHOR"),
            NativePointReference(p30.points[0].point_id, "P30_RELATIVE_SHAPE"),
        ),
        method_version="method-v1",
    )
    derived = DerivedCurve(
        derived_curve_id=None,
        method_version="method-v1",
        status=FusionStatus.COMPOSITE_AVAILABLE_UNCALIBRATED,
        failure_reason=None,
        source_p5_vintage_id=p5_id,
        source_p30_vintage_id=p30_id,
        points=(point,),
        support_mw=(-100.0, -100.0),
    )
    derived_id = store.upsert_derived_curve(
        state_id,
        derived,
        gap_minus_200=-4.0,
        gap_plus_200=11.0,
        created_at=parse_nem_datetime("2026-07-21 09:00"),
    )
    assert (
        store.upsert_derived_curve(
            state_id,
            derived,
            gap_minus_200=-4.0,
            gap_plus_200=11.0,
            created_at=parse_nem_datetime("2026-07-21 09:00"),
        )
        == derived_id
    )
    assert store.upsert_derived_curves(
        (
            DerivedCurveWrite(
                asof_state_id=state_id,
                curve=derived,
                gap_minus_200=-4.0,
                gap_plus_200=11.0,
                created_at=parse_nem_datetime("2026-07-21 09:00"),
            ),
        )
    ) == (derived_id,)
    loaded = store.load_derived_curve(state_id, "method-v1")
    assert loaded is not None
    assert loaded.points[0].origin is PointOrigin.P30_DERIVED_ON_P5_BASE
    assert {reference.lineage_role for reference in loaded.points[0].source_points} == {
        "P5_LEFT_ANCHOR",
        "P30_RELATIVE_SHAPE",
    }
    assert store.derived_gaps(state_id, "method-v1") == (-4.0, 11.0)
    counts = store.table_counts()
    assert counts["derived_curve"] == 1
    assert counts["derived_point"] == 1
    assert counts["derived_point_source"] == 2
    assert store.integrity_report().ok


def _build_result(store: SQLiteStore, manifest: Path, status: BuildStatus) -> BuildResult:
    return BuildResult(
        delivery_date=date(2026, 1, 10),
        region_id="NSW1",
        derived_source_start=date(2026, 1, 9),
        derived_source_end=date(2026, 1, 10),
        source_file_count=2,
        source_member_count=2,
        source_record_count=10,
        target_count=288,
        p5_vintage_count=1,
        p30_vintage_count=1,
        native_point_count=6,
        as_of_state_count=1,
        composite_available_count=1,
        fusion_failure_count=0,
        warning_count=0,
        rejection_count=0,
        manifest_path=manifest,
        database_path=store.database_path,
        status=status,
        summary="fixture build",
    )


def _write_success_manifest(store: SQLiteStore, manifest: Path, result: BuildResult) -> None:
    result_payload = asdict(result)
    for field in ("delivery_date", "derived_source_start", "derived_source_end"):
        result_payload[field] = result_payload[field].isoformat()
    result_payload["manifest_path"] = str(result.manifest_path.resolve())
    result_payload["database_path"] = str(result.database_path.resolve())
    integrity_payload = asdict(store.integrity_report())
    manifest.write_text(
        json.dumps(
            {
                "manifest_schema_version": "1",
                "database_schema_version": SCHEMA_VERSION,
                "requested_delivery_day": result.delivery_date.isoformat(),
                "region": result.region_id,
                "build_status": result.status.value,
                "candidate_source_coverage": {
                    "source_start": result.derived_source_start.isoformat(),
                    "source_end": result.derived_source_end.isoformat(),
                },
                "database_integrity": integrity_payload,
                "build_result": result_payload,
            }
        ),
        encoding="utf-8",
    )


def test_only_successful_build_with_database_and_manifest_is_available(
    store: SQLiteStore, tmp_path: Path
) -> None:
    manifest = tmp_path / "2026-01-10.manifest.json"
    success_id = store.start_build(
        delivery_date=date(2026, 1, 10),
        region_id="NSW1",
        derived_source_start=date(2026, 1, 9),
        derived_source_end=date(2026, 1, 10),
        manifest_path=manifest,
    )
    success_result = _build_result(store, manifest, BuildStatus.SUCCESS)
    store.finish_build(success_id, success_result)
    _write_success_manifest(store, manifest, success_result)
    failed_id = store.start_build(
        delivery_date=date(2026, 1, 11),
        region_id="NSW1",
        derived_source_start=date(2026, 1, 10),
        derived_source_end=date(2026, 1, 11),
        manifest_path=tmp_path / "failed.manifest.json",
    )
    store.fail_build(failed_id, "network unavailable")
    assert store.available_delivery_days() == (date(2026, 1, 10),)
    assert store.get_build_run(success_id).status is BuildStatus.SUCCESS
    assert store.get_build_run(failed_id).status is BuildStatus.FAILED

    manifest.write_text("not-json", encoding="utf-8")
    assert store.available_delivery_days() == ()
    _write_success_manifest(store, manifest, success_result)
    assert store.available_delivery_days() == (date(2026, 1, 10),)
    manifest.unlink()
    assert store.available_delivery_days() == ()
