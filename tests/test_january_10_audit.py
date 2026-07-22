"""Bounded reconciliation of the checked 2026-01-10 12:30 official rows.

These tests deliberately do not assert the report's full-day January totals.
They verify all 60 retained vintages for one target and are therefore an
offline fixture audit, not the real-source full-day integration audit.
"""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from nem_curve_explorer.config import load_config, parse_nem_datetime, to_nem_iso
from nem_curve_explorer.curves.composite import COMPOSITE_METHOD_VERSION
from nem_curve_explorer.curves.service import CurveService
from nem_curve_explorer.models import (
    AvailabilityBasis,
    BuildStatus,
    CurveQualityStatus,
    FusionStatus,
    PointOrigin,
    Product,
)
from nem_curve_explorer.pipeline.audit import run_delivery_day_audit
from nem_curve_explorer.storage.sqlite_store import SQLiteStore

if TYPE_CHECKING:
    from conftest import Checked1230Database


_JANUARY_ACCEPTANCE_COUNTS = {
    "NSW1 five-minute targets": 288,
    "P5 target-vintage combinations": 3456,
    "P5 native targets": 288,
    "P5 minimum vintages per target": 12,
    "P5 maximum vintages per target": 12,
    "P5 targets outside 12 vintages": 0,
    "P5 delivery-grid mismatches": 0,
    "P30 target-vintage combinations": 2664,
    "native half-hour P30 targets": 48,
    "P30 minimum vintages per target": 32,
    "P30 maximum vintages per target": 79,
    "P30 targets outside 32-79 vintages": 0,
    "incompatible native P30 targets": 0,
    "NSW own-shock scenario points": 29016,
    "P5 own-shock points": 10368,
    "P30 own-shock points": 18648,
    "missing own-shock scenarios": 0,
    "native scenario-set mismatches": 0,
    "five-minute as-of states": 18728,
    "half-hour-target as-of states": 15848,
    "other-target as-of states": 2880,
    "P5 non-valid native curves": 96,
    "zero-price P5 curves": 96,
    "distinct zero-price P5 runs": 8,
    "zero-price runs outside 12 curves": 0,
    "zero-price quality-status mismatches": 0,
    "stored native duplicate rows": 0,
    "ambiguous availability groups": 0,
    "source timestamps at/after target": 0,
    "strict timing rejects": 0,
    "latest-selection rejects": 0,
}


def _point_map(points: tuple) -> dict[float, object]:
    return {point.shock_mw: point for point in points}


def test_checked_1230_fixture_bounded_counts_are_reconciled_not_full_day_totals(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    counts = context.store.table_counts()
    assert len(context.p5_vintage_ids) == 12
    assert len(context.p30_vintage_ids) == 48
    assert len(context.as_of_states) == 285
    assert context.as_of_states[0] == parse_nem_datetime("2026-01-09 12:50:00")
    assert context.as_of_states[-1] == parse_nem_datetime("2026-01-10 12:29:59")
    assert counts["curve_vintage"] == 60
    assert counts["curve_point"] == 432  # 12 * 4 P5 plus 48 * 8 P30, including bases.
    assert counts["asof_state"] == 285
    assert counts["derived_curve"] == 285

    with context.store.connection(read_only=True) as connection:
        vintage_counts = dict(
            connection.execute(
                "SELECT product, COUNT(*) FROM curve_vintage GROUP BY product"
            ).fetchall()
        )
        point_counts = dict(
            connection.execute(
                """
                SELECT v.product, COUNT(*)
                FROM curve_point p JOIN curve_vintage v ON v.vintage_id = p.vintage_id
                GROUP BY v.product
                """
            ).fetchall()
        )
        scenario_counts = dict(
            connection.execute(
                """
                SELECT v.product, COUNT(*)
                FROM curve_point p JOIN curve_vintage v ON v.vintage_id = p.vintage_id
                WHERE p.is_base = 0 GROUP BY v.product
                """
            ).fetchall()
        )
        quality_counts = dict(
            connection.execute(
                "SELECT quality_status, COUNT(*) FROM curve_vintage GROUP BY quality_status"
            ).fetchall()
        )
        fusion_counts = dict(
            connection.execute(
                "SELECT fusion_status, COUNT(*) FROM derived_curve GROUP BY fusion_status"
            ).fetchall()
        )
    assert vintage_counts == {"P5": 12, "P30": 48}
    assert point_counts == {"P5": 48, "P30": 384}
    assert scenario_counts == {"P5": 36, "P30": 336}
    assert quality_counts == {"SUSPICIOUS": 1, "VALID": 59}
    assert fusion_counts == {
        "COMPOSITE_AVAILABLE_UNCALIBRATED": 11,
        "P5_NOT_YET_AVAILABLE": 273,
        "SOURCE_QUALITY_FAILED": 1,
    }


def test_checked_fixture_exercises_extended_january_audit_diagnostics(
    checked_1230_database: Checked1230Database,
) -> None:
    report = run_delivery_day_audit(
        checked_1230_database.store,
        date(2026, 1, 10),
    )
    actual = {metric.name: metric.actual for metric in report.metrics}

    assert actual["NSW1 five-minute targets"] == 1
    assert actual["P5 target-vintage combinations"] == 12
    assert actual["P5 minimum vintages per target"] == 12
    assert actual["P5 maximum vintages per target"] == 12
    assert actual["P5 delivery-grid mismatches"] == 287
    assert actual["P30 target-vintage combinations"] == 48
    assert actual["P30 minimum vintages per target"] == 48
    assert actual["P30 maximum vintages per target"] == 48
    assert actual["missing own-shock scenarios"] == 0
    assert actual["native scenario-set mismatches"] == 0
    assert actual["P5 non-valid native curves"] == 1
    assert actual["zero-price P5 curves"] == 1
    assert actual["distinct zero-price P5 runs"] == 1
    assert actual["zero-price runs outside 12 curves"] == 1
    assert actual["zero-price quality-status mismatches"] == 0
    assert actual["stored native duplicate rows"] == 0
    assert actual["ambiguous availability groups"] == 0
    assert actual["strict timing rejects"] == 0
    assert actual["latest-selection rejects"] == 0


def test_checked_native_final_coordinates_counts_origins_and_source_provenance(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    bundle = context.service.get_curve_bundle(
        context.target, parse_nem_datetime("2026-01-10 12:29:59")
    )
    assert bundle.p5_curve is not None
    assert bundle.p30_curve is not None
    p5 = bundle.p5_curve
    p30 = bundle.p30_curve

    assert [point.shock_mw for point in p5.points] == [-200.0, 0.0, 200.0, 350.0]
    assert [point.absolute_requirement_mw for point in p5.points] == pytest.approx(
        [8757.75, 8957.75, 9157.75, 9307.75]
    )
    assert [point.price_per_mwh for point in p5.points] == pytest.approx(
        [12.24281, 20.44894, 39.26, 60.66655]
    )
    assert [point.relative_price_per_mwh for point in p5.points] == pytest.approx(
        [-8.20613, 0.0, 18.81106, 40.21761], abs=1e-6
    )
    assert {point.origin for point in p5.points} == {PointOrigin.P5_DIRECT}

    assert [point.shock_mw for point in p30.points] == [
        -500.0,
        -200.0,
        -100.0,
        0.0,
        100.0,
        200.0,
        500.0,
        1000.0,
    ]
    assert [point.absolute_requirement_mw for point in p30.points] == pytest.approx(
        [8424.35, 8724.35, 8824.35, 8924.35, 9024.35, 9124.35, 9424.35, 9924.35]
    )
    assert [point.price_per_mwh for point in p30.points] == pytest.approx(
        [6.22883, 8.00943, 8.82785, 12.18288, 13.21521, 20.00602, 36.0601, 78.0]
    )
    assert [point.relative_price_per_mwh for point in p30.points] == pytest.approx(
        [-5.95405, -4.17345, -3.35503, 0.0, 1.03233, 7.82314, 23.87722, 65.81712],
        abs=1e-6,
    )
    assert {point.origin for point in p30.points} == {PointOrigin.P30_DIRECT}

    for curve in (p5, p30):
        assert curve.vintage_id is not None
        assert curve.base_source_id is not None
        assert curve.sensitivity_source_id is not None
        for point in curve.points:
            assert point.point_id is not None
            assert point.vintage_id == curve.vintage_id
            assert point.source_id is not None
            assert point.source_row > 0
            assert point.source_member
            assert point.source_column


def test_checked_final_composite_has_exact_nine_points_method_and_origins(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    bundle = context.service.get_curve_bundle(
        context.target, parse_nem_datetime("2026-01-10 12:29:59")
    )
    composite = bundle.composite_curve

    assert composite.status is FusionStatus.COMPOSITE_AVAILABLE_UNCALIBRATED
    assert composite.method_version == COMPOSITE_METHOD_VERSION
    assert [point.shock_mw for point in composite.points] == [
        -500.0,
        -200.0,
        -100.0,
        0.0,
        100.0,
        200.0,
        350.0,
        500.0,
        1000.0,
    ]
    assert [point.absolute_requirement_mw for point in composite.points] == pytest.approx(
        [8457.75, 8757.75, 8857.75, 8957.75, 9057.75, 9157.75, 9307.75, 9457.75, 9957.75]
    )
    assert [point.relative_price_per_mwh for point in composite.points] == pytest.approx(
        [-9.98673, -8.20613, -5.37137, 0.0, 6.52629, 18.81106, 40.21761, 48.24465, 90.18455],
        abs=1e-6,
    )
    assert [point.absolute_price_per_mwh for point in composite.points] == pytest.approx(
        [10.46221, 12.24281, 15.07757, 20.44894, 26.97523, 39.26, 60.66655, 68.69359, 110.63349],
        abs=1e-6,
    )
    direct = {point.shock_mw for point in composite.points if point.origin is PointOrigin.P5_DIRECT}
    derived = {
        point.shock_mw
        for point in composite.points
        if point.origin is PointOrigin.P30_DERIVED_ON_P5_BASE
    }
    assert direct == {-200.0, 0.0, 200.0, 350.0}
    assert derived == {-500.0, -100.0, 100.0, 500.0, 1000.0}
    assert all(point.method_version == COMPOSITE_METHOD_VERSION for point in composite.points)


def test_checked_final_lineage_names_exact_native_point_ids_and_roles(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    bundle = context.service.get_curve_bundle(
        context.target, parse_nem_datetime("2026-01-10 12:29:59")
    )
    assert bundle.p5_curve is not None
    assert bundle.p30_curve is not None
    p5_points = _point_map(bundle.p5_curve.points)
    p30_points = _point_map(bundle.p30_curve.points)
    derived_points = _point_map(bundle.composite_curve.points)

    for shock in (-200.0, 0.0, 200.0, 350.0):
        point = derived_points[shock]
        assert point.source_p5_vintage_id == bundle.p5_curve.vintage_id
        assert point.source_p30_vintage_id == bundle.p30_curve.vintage_id
        lineage = [(source.native_point_id, source.lineage_role) for source in point.source_points]
        assert lineage == [(p5_points[shock].point_id, "P5_DIRECT")]

    negative_tail_roles = {
        source.lineage_role: source.native_point_id
        for source in derived_points[-500.0].source_points
    }
    assert negative_tail_roles == {
        "P5_BASE": p5_points[0.0].point_id,
        "P5_NEGATIVE_TAIL_ANCHOR": p5_points[-200.0].point_id,
        "P30_BASE": p30_points[0.0].point_id,
        "P30_NEGATIVE_TAIL_ANCHOR": p30_points[-200.0].point_id,
        "P30_TAIL_POINT": p30_points[-500.0].point_id,
    }
    minus_100_roles = {
        source.lineage_role: source.native_point_id
        for source in derived_points[-100.0].source_points
    }
    assert minus_100_roles == {
        "P5_BASE": p5_points[0.0].point_id,
        "P5_LEFT_ANCHOR": p5_points[-200.0].point_id,
        "P30_BASE": p30_points[0.0].point_id,
        "P30_INTERIOR_POINT": p30_points[-100.0].point_id,
        "P30_LEFT_COMMON_SHOCK": p30_points[-200.0].point_id,
    }
    plus_100_roles = {
        source.lineage_role: source.native_point_id
        for source in derived_points[100.0].source_points
    }
    assert plus_100_roles == {
        "P5_LEFT_ANCHOR": p5_points[0.0].point_id,
        "P5_RIGHT_ANCHOR": p5_points[200.0].point_id,
        "P30_BASE": p30_points[0.0].point_id,
        "P30_INTERIOR_POINT": p30_points[100.0].point_id,
        "P30_RIGHT_COMMON_SHOCK": p30_points[200.0].point_id,
    }
    for shock in (500.0, 1000.0):
        positive_tail_roles = {
            source.lineage_role: source.native_point_id
            for source in derived_points[shock].source_points
        }
        assert positive_tail_roles == {
            "P5_BASE": p5_points[0.0].point_id,
            "P5_POSITIVE_TAIL_ANCHOR": p5_points[350.0].point_id,
            "P30_BASE": p30_points[0.0].point_id,
            "P30_INTERPOLATION_LEFT": p30_points[200.0].point_id,
            "P30_INTERPOLATION_RIGHT": p30_points[500.0].point_id,
            "P30_TAIL_POINT": p30_points[shock].point_id,
        }


def test_checked_effective_mappings_are_applied_and_p30_rows_retain_provenance(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    assert dict(context.p5_shocks) == {"1": 200.0, "2": -200.0, "3": 350.0}
    assert dict(context.p30_shocks) == {
        "1": 100.0,
        "2": -100.0,
        "3": 200.0,
        "4": -200.0,
        "5": 500.0,
        "6": -500.0,
        "7": 1000.0,
    }
    p5_offsets = context.store.load_scenario_offsets(Product.P5, context.p5_mapping_version)
    assert {offset.scenario_id: offset.delta_mw for offset in p5_offsets} == dict(context.p5_shocks)
    assert {offset.source_row for offset in p5_offsets} == {3, 4, 5}
    assert all(offset.source_id is not None for offset in p5_offsets)
    assert all(
        offset.source_member == "PUBLIC_ARCHIVE#P5MIN_SCENARIODEMAND#FILE01#202601010000.CSV"
        for offset in p5_offsets
    )
    p30_offsets = context.store.load_scenario_offsets(Product.P30, context.p30_mapping_version)
    assert {offset.scenario_id: offset.delta_mw for offset in p30_offsets} == dict(
        context.p30_shocks
    )
    assert {offset.source_row for offset in p30_offsets} == {335, 336, 337, 338, 339, 340, 385}
    assert all(offset.source_id is not None for offset in p30_offsets)
    assert all(
        offset.source_member == "PUBLIC_ARCHIVE#PREDISPATCHSCENARIODEMAND#FILE01#202601010000.CSV"
        for offset in p30_offsets
    )

    first_p5 = context.store.load_native_curve(context.p5_vintage_ids[0])
    final_p5 = context.store.load_native_curve(context.p5_vintage_ids[-1])
    assert first_p5.quality_status is CurveQualityStatus.SUSPICIOUS
    mapped_points = {
        point.scenario_id: point.shock_mw for point in final_p5.points if not point.is_base
    }
    assert mapped_points == {
        "1": 200.0,
        "2": -200.0,
        "3": 350.0,
    }


def test_checked_state_references_are_strict_latest_and_do_not_duplicate_p30_points(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    with context.store.connection(read_only=True) as connection:
        timing_violations = connection.execute(
            """
            SELECT COUNT(*)
            FROM asof_state a
            JOIN curve_vintage v
              ON v.vintage_id IN (a.latest_p5_vintage_id, a.latest_p30_vintage_id)
            WHERE NOT (v.available_at < a.as_of_datetime
                       AND a.as_of_datetime < a.target_datetime
                       AND v.available_at < a.target_datetime)
            """
        ).fetchone()[0]
        p5_not_latest = connection.execute(
            """
            SELECT COUNT(*) FROM asof_state a
            WHERE EXISTS (
                SELECT 1 FROM curve_vintage newer
                LEFT JOIN curve_vintage selected ON selected.vintage_id = a.latest_p5_vintage_id
                WHERE newer.product = 'P5'
                  AND newer.target_datetime = a.target_datetime
                  AND newer.available_at < a.as_of_datetime
                  AND newer.available_at < a.target_datetime
                  AND (selected.vintage_id IS NULL OR newer.available_at > selected.available_at)
            )
            """
        ).fetchone()[0]
        p30_not_latest = connection.execute(
            """
            SELECT COUNT(*) FROM asof_state a
            WHERE EXISTS (
                SELECT 1 FROM curve_vintage newer
                LEFT JOIN curve_vintage selected ON selected.vintage_id = a.latest_p30_vintage_id
                WHERE newer.product = 'P30'
                  AND newer.target_datetime = a.target_datetime
                  AND newer.available_at < a.as_of_datetime
                  AND newer.available_at < a.target_datetime
                  AND (selected.vintage_id IS NULL OR newer.available_at > selected.available_at)
            )
            """
        ).fetchone()[0]
        p30_points = connection.execute(
            """
            SELECT COUNT(*) FROM curve_point p
            JOIN curve_vintage v ON v.vintage_id = p.vintage_id
            WHERE v.product = 'P30'
            """
        ).fetchone()[0]
        repeated_reference_count = connection.execute(
            """
            SELECT MAX(reference_count) FROM (
                SELECT COUNT(*) AS reference_count FROM asof_state
                WHERE latest_p30_vintage_id IS NOT NULL
                GROUP BY latest_p30_vintage_id
            )
            """
        ).fetchone()[0]
    assert timing_violations == 0
    assert p5_not_latest == 0
    assert p30_not_latest == 0
    assert p30_points == 48 * 8
    assert repeated_reference_count > 1
    assert context.store.integrity_report().ok


@pytest.mark.integration
def test_full_day_january_audit_is_opt_in_and_never_downloads_during_pytest() -> None:
    """Verify an already-built real-source day without network or build activity."""
    if os.environ.get("NEM_CURVE_EXPLORER_RUN_INTEGRATION") != "1":
        pytest.skip("set NEM_CURVE_EXPLORER_RUN_INTEGRATION=1 after build-day")
    config = load_config()
    if not config.database_path.is_file():
        pytest.fail("build-day 2026-01-10 must complete before the integration audit")
    day = date(2026, 1, 10)
    store = SQLiteStore(config.database_path)
    assert day in store.available_delivery_days(region_id=config.region_id), (
        "configured database has no successful, manifest-reconciled 2026-01-10 build"
    )

    with store.connection(read_only=True) as connection:
        successful_build = connection.execute(
            """
            SELECT build_run_id, status, manifest_path, database_path
            FROM build_run
            WHERE delivery_date = ? AND region_id = ? AND status = ?
            ORDER BY finished_at DESC, build_run_id DESC
            LIMIT 1
            """,
            (day.isoformat(), config.region_id, BuildStatus.SUCCESS.value),
        ).fetchone()
    assert successful_build is not None
    assert successful_build["status"] == BuildStatus.SUCCESS.value
    assert Path(successful_build["database_path"]).resolve() == config.database_path.resolve()
    assert Path(successful_build["manifest_path"]).is_file()

    integrity = store.integrity_report()
    assert integrity.integrity_messages == ("ok",)
    assert integrity.foreign_keys_enabled
    assert integrity.foreign_key_violations == ()
    assert not any(integrity.duplicate_counts.values()), integrity.duplicate_counts
    assert not any(integrity.orphan_counts.values()), integrity.orphan_counts
    assert integrity.missing_indexes == ()
    assert integrity.ok

    report = run_delivery_day_audit(store, day, region_id=config.region_id)
    actual = {metric.name: metric.actual for metric in report.metrics}
    assert actual == _JANUARY_ACCEPTANCE_COUNTS
    mismatches = [
        f"{metric.name}: expected={metric.expected}, actual={metric.actual}"
        for metric in report.metrics
        if not metric.matches
    ]
    assert report.matches, "; ".join(mismatches)

    target = parse_nem_datetime("2026-01-10 12:30:00")
    final_as_of = parse_nem_datetime("2026-01-10 12:29:59")
    bundle = CurveService(store, region_id=config.region_id).get_curve_bundle(
        target,
        final_as_of,
    )
    assert bundle.p5_curve is not None
    assert bundle.p30_curve is not None
    assert bundle.p5_curve.base_requirement_mw == pytest.approx(8957.75, abs=1e-9)
    assert bundle.p5_curve.base_rrp_per_mwh == pytest.approx(20.44894, abs=1e-9)
    assert bundle.p30_curve.base_requirement_mw == pytest.approx(8924.35, abs=1e-9)
    assert bundle.p30_curve.base_rrp_per_mwh == pytest.approx(12.18288, abs=1e-9)
    assert bundle.p5_selection.available_at == parse_nem_datetime("2026-01-10 12:27:42")
    assert bundle.p5_selection.availability_basis is AvailabilityBasis.LASTCHANGED_PROXY
    assert bundle.p30_selection.available_at == parse_nem_datetime("2026-01-10 12:08:25")
    assert bundle.p30_selection.availability_basis is AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP
    assert bundle.composite_curve.status is FusionStatus.COMPOSITE_AVAILABLE_UNCALIBRATED
    assert len(bundle.composite_curve.points) == 9
    assert bundle.diagnostics.p5_p30_gap_minus_200 == pytest.approx(-4.03268, abs=1e-6)
    assert bundle.diagnostics.p5_p30_gap_plus_200 == pytest.approx(10.98792, abs=1e-6)

    with store.connection(read_only=True) as connection:
        target_history = {
            row["product"]: row
            for row in connection.execute(
                """
                SELECT product, COUNT(*) AS vintage_count,
                       MIN(available_at) AS first_available_at,
                       MAX(available_at) AS final_available_at
                FROM curve_vintage
                WHERE target_datetime = ? AND region_id = ? AND intervention = 0
                GROUP BY product
                """,
                (to_nem_iso(target), config.region_id),
            ).fetchall()
        }
        future_reference_count = int(
            connection.execute(
                """
                SELECT COUNT(*)
                FROM asof_state state
                JOIN curve_vintage vintage
                  ON vintage.vintage_id IN (
                       state.latest_p5_vintage_id, state.latest_p30_vintage_id
                     )
                WHERE state.region_id = ?
                  AND state.target_datetime > ? AND state.target_datetime <= ?
                  AND (vintage.available_at >= state.as_of_datetime
                       OR vintage.available_at >= state.target_datetime)
                """,
                (
                    config.region_id,
                    "2026-01-10T00:00:00+10:00",
                    "2026-01-11T00:00:00+10:00",
                ),
            ).fetchone()[0]
        )

    assert target_history[Product.P5.value]["vintage_count"] == 12
    assert target_history[Product.P5.value]["final_available_at"] == to_nem_iso(
        bundle.p5_selection.available_at
    )
    assert target_history[Product.P30.value]["vintage_count"] == 48
    assert target_history[Product.P30.value]["first_available_at"] == to_nem_iso(
        parse_nem_datetime("2026-01-09 12:47:17")
    )
    assert target_history[Product.P30.value]["final_available_at"] == to_nem_iso(
        bundle.p30_selection.available_at
    )
    assert bundle.p5_selection.available_at < final_as_of < target
    assert bundle.p30_selection.available_at < final_as_of < target
    assert future_reference_count == 0
