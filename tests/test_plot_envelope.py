"""Target-specific full-history plot-envelope contracts."""

from __future__ import annotations

import sqlite3
from dataclasses import replace
from datetime import datetime, timedelta
from math import isfinite
from typing import TYPE_CHECKING

import pytest

from nem_curve_explorer.config import parse_nem_datetime
from nem_curve_explorer.curves.service import (
    AXIS_PADDING_FRACTION,
    PRICE_FALLBACK_SPAN_PER_MWH,
    REQUIREMENT_FALLBACK_SPAN_MW,
    TARGET_PLOT_ENVELOPE_SCOPE,
    CurveService,
    padded_axis_bounds,
)
from nem_curve_explorer.models import Product
from nem_curve_explorer.storage.sqlite_store import (
    SQLiteStore,
    TargetPlotHistory,
    TargetPlotPointRecord,
)

if TYPE_CHECKING:
    from pathlib import Path

    from conftest import Checked1230Database


def _raw_extrema(points: tuple[tuple[float, float], ...]) -> tuple[float, float, float, float]:
    return (
        min(point[0] for point in points),
        max(point[0] for point in points),
        min(point[1] for point in points),
        max(point[1] for point in points),
    )


def _clone_checked_store(
    context: Checked1230Database,
    destination: Path,
) -> SQLiteStore:
    with (
        sqlite3.connect(context.store.database_path) as source,
        sqlite3.connect(destination) as target,
    ):
        source.backup(target)
    return SQLiteStore(destination)


def test_checked_envelope_covers_distinct_referenced_native_and_successful_derived_history(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    history = context.store.load_target_plot_history(
        context.target,
        method_version=context.service.method_version,
    )
    envelope = context.service.get_target_plot_envelope(context.target)

    assert history.asof_state_count == len(context.as_of_states) == 285
    assert history.p5_vintage_ids == context.p5_vintage_ids
    assert history.p30_vintage_ids == context.p30_vintage_ids
    assert len(history.native_points) == 12 * 4 + 48 * 8
    assert history.successful_composite_count == 11
    assert len(history.derived_points) == 11 * 9
    assert envelope.asof_state_count == 285
    assert envelope.distinct_p5_vintage_count == 12
    assert envelope.distinct_p30_vintage_count == 48
    assert envelope.successful_composite_count == 11
    assert envelope.scope == TARGET_PLOT_ENVELOPE_SCOPE

    absolute = tuple(
        (point.absolute_requirement_mw, point.absolute_price_per_mwh)
        for point in (*history.native_points, *history.derived_points)
    )
    relative = tuple(
        (point.shock_mw, point.relative_price_per_mwh)
        for point in (*history.native_points, *history.derived_points)
    )
    assert envelope.absolute_bounds == padded_axis_bounds(
        absolute,
        x_fallback_span=REQUIREMENT_FALLBACK_SPAN_MW,
        y_fallback_span=PRICE_FALLBACK_SPAN_PER_MWH,
    )
    assert envelope.relative_bounds == padded_axis_bounds(
        relative,
        x_fallback_span=REQUIREMENT_FALLBACK_SPAN_MW,
        y_fallback_span=PRICE_FALLBACK_SPAN_PER_MWH,
        include_zero=True,
    )

    raw_x_min, raw_x_max, raw_y_min, raw_y_max = _raw_extrema(absolute)
    assert raw_x_min == pytest.approx(7439.24)
    assert raw_x_max == pytest.approx(10318.45)
    assert raw_y_min == pytest.approx(-27.0)
    assert raw_y_max == pytest.approx(116.59662)
    assert envelope.absolute_bounds.x_min < raw_x_min
    assert envelope.absolute_bounds.x_max > raw_x_max
    assert envelope.absolute_bounds.y_min < raw_y_min
    assert envelope.absolute_bounds.y_max > raw_y_max


def test_relative_history_uses_each_native_products_own_base_and_contains_zero(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    history = context.store.load_target_plot_history(
        context.target,
        method_version=context.service.method_version,
    )
    for product, vintage_ids in (
        (Product.P5, context.p5_vintage_ids),
        (Product.P30, context.p30_vintage_ids),
    ):
        expected = {
            (
                point.shock_mw,
                point.price_per_mwh - curve.base_rrp_per_mwh,
            )
            for vintage_id in vintage_ids
            for curve in (context.store.load_native_curve(vintage_id),)
            if curve.base_rrp_per_mwh is not None
            for point in curve.points
        }
        actual = {
            (point.shock_mw, point.relative_price_per_mwh)
            for point in history.native_points
            if point.product is product
        }
        assert expected == actual

    bounds = context.service.get_target_plot_envelope(context.target).relative_bounds
    assert bounds.x_min < 0.0 < bounds.x_max
    assert bounds.y_min < 0.0 < bounds.y_max


def test_target_scope_excludes_other_targets_and_unreferenced_native_vintages(
    checked_1230_database: Checked1230Database,
    tmp_path: Path,
) -> None:
    context = checked_1230_database
    store = _clone_checked_store(context, tmp_path / "scope.sqlite3")
    service = CurveService(store)
    before = service.get_target_plot_envelope(context.target)
    source = store.load_native_curve(context.p5_vintage_ids[-1])

    def extreme_curve(run_id: str, target_datetime: datetime):
        return replace(
            source,
            vintage_id=None,
            run_id=run_id,
            target_datetime=target_datetime,
            base_requirement_mw=1_000_000.0,
            base_rrp_per_mwh=-1_000_000.0,
            points=tuple(
                replace(
                    point,
                    point_id=None,
                    vintage_id=None,
                    absolute_requirement_mw=1_000_000.0 + point.shock_mw,
                    price_per_mwh=-1_000_000.0 + point.shock_mw,
                    relative_price_per_mwh=point.shock_mw,
                    source_point_key=f"{point.source_point_key}:{run_id}",
                )
                for point in source.points
            ),
        )

    store.upsert_native_curve(extreme_curve("UNREFERENCED_EXTREME", context.target))
    other_target = context.target + timedelta(minutes=30)
    other_id = store.upsert_native_curve(extreme_curve("OTHER_TARGET_EXTREME", other_target))
    store.upsert_asof_state(
        target_datetime=other_target,
        as_of_datetime=context.target + timedelta(minutes=10),
        latest_p5_vintage_id=other_id,
        latest_p30_vintage_id=None,
    )

    assert service.get_target_plot_envelope(context.target) == before


def test_repeated_p30_references_are_deduplicated_and_suspicious_raw_is_drawable(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    history = context.store.load_target_plot_history(
        context.target,
        method_version=context.service.method_version,
    )
    with context.store.connection(read_only=True) as connection:
        repeated = connection.execute(
            """
            SELECT latest_p30_vintage_id, COUNT(*) AS uses
            FROM asof_state
            WHERE region_id = 'NSW1' AND target_datetime = ?
              AND latest_p30_vintage_id IS NOT NULL
            GROUP BY latest_p30_vintage_id HAVING COUNT(*) > 1
            """,
            (context.target.isoformat(),),
        ).fetchall()
        failed_count = int(
            connection.execute(
                """
                SELECT COUNT(*) FROM derived_curve AS dc
                JOIN asof_state AS state ON state.asof_state_id = dc.asof_state_id
                WHERE state.target_datetime = ? AND dc.method_version = ?
                  AND dc.fusion_status <> 'COMPOSITE_AVAILABLE_UNCALIBRATED'
                """,
                (context.target.isoformat(), context.service.method_version),
            ).fetchone()[0]
        )
    assert repeated
    assert len(history.p30_vintage_ids) == 48
    assert len(tuple(point for point in history.native_points if point.product is Product.P30)) == (
        48 * 8
    )
    assert failed_count > 0
    assert len(history.derived_points) == history.successful_composite_count * 9

    suspicious = context.store.load_native_curve(context.p5_vintage_ids[0])
    suspicious_coordinates = {
        (
            point.absolute_requirement_mw,
            point.price_per_mwh,
            point.shock_mw,
            point.relative_price_per_mwh,
        )
        for point in suspicious.points
    }
    history_coordinates = {
        (
            point.absolute_requirement_mw,
            point.absolute_price_per_mwh,
            point.shock_mw,
            point.relative_price_per_mwh,
        )
        for point in history.native_points
        if point.product is Product.P5
    }
    assert suspicious_coordinates <= history_coordinates


def test_padding_is_deterministic_filters_nonfinite_and_preserves_negative_prices() -> None:
    points = ((10.0, -20.0), (30.0, 40.0), (float("nan"), 999.0), (20.0, float("inf")))
    first = padded_axis_bounds(
        points,
        x_fallback_span=10.0,
        y_fallback_span=1.0,
    )
    second = padded_axis_bounds(
        points,
        x_fallback_span=10.0,
        y_fallback_span=1.0,
    )
    assert first == second
    assert first.x_min == pytest.approx(10.0 - 20.0 * AXIS_PADDING_FRACTION)
    assert first.x_max == pytest.approx(30.0 + 20.0 * AXIS_PADDING_FRACTION)
    assert first.y_min == pytest.approx(-20.0 - 60.0 * AXIS_PADDING_FRACTION)
    assert first.y_max == pytest.approx(40.0 + 60.0 * AXIS_PADDING_FRACTION)
    assert first.y_min < -20.0
    assert all(isfinite(value) for value in (first.x_min, first.x_max, first.y_min, first.y_max))


def test_zero_span_and_all_nonfinite_inputs_have_explicit_fallback_limits() -> None:
    bounds = padded_axis_bounds(
        ((7.0, -3.0),),
        x_fallback_span=10.0,
        y_fallback_span=2.0,
    )
    assert bounds.x_min == pytest.approx(2.0)
    assert bounds.x_max == pytest.approx(12.0)
    assert bounds.y_min == pytest.approx(-4.0)
    assert bounds.y_max == pytest.approx(-2.0)

    empty = padded_axis_bounds(
        ((float("nan"), float("inf")),),
        x_fallback_span=10.0,
        y_fallback_span=2.0,
        include_zero=True,
    )
    assert (empty.x_min, empty.x_max, empty.y_min, empty.y_max) == (-5.0, 5.0, -1.0, 1.0)


def test_service_filters_nonfinite_history_points() -> None:
    target = parse_nem_datetime("2026-01-10 12:30:00")
    history = TargetPlotHistory(
        asof_state_count=2,
        p5_vintage_ids=(1,),
        p30_vintage_ids=(2,),
        native_points=(
            TargetPlotPointRecord(Product.P5, 100.0, -5.0, 0.0, 0.0),
            TargetPlotPointRecord(
                Product.P30,
                float("inf"),
                5000.0,
                1000.0,
                float("inf"),
            ),
        ),
        derived_points=(TargetPlotPointRecord(None, 110.0, 10.0, 10.0, float("nan")),),
        successful_composite_count=1,
    )

    class HistoryOnlyStore:
        def load_target_plot_history(self, *args: object, **kwargs: object) -> TargetPlotHistory:
            return history

    envelope = CurveService(HistoryOnlyStore()).get_target_plot_envelope(target)  # type: ignore[arg-type]
    assert envelope.absolute_bounds == padded_axis_bounds(
        ((100.0, -5.0), (110.0, 10.0)),
        x_fallback_span=REQUIREMENT_FALLBACK_SPAN_MW,
        y_fallback_span=PRICE_FALLBACK_SPAN_PER_MWH,
    )
    assert envelope.relative_bounds == padded_axis_bounds(
        ((0.0, 0.0),),
        x_fallback_span=REQUIREMENT_FALLBACK_SPAN_MW,
        y_fallback_span=PRICE_FALLBACK_SPAN_PER_MWH,
        include_zero=True,
    )


def test_envelope_is_independent_of_selected_asof_and_does_not_mutate_bundle(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    early = context.service.get_curve_bundle(context.target, context.as_of_states[0])
    envelope_before = context.service.get_target_plot_envelope(context.target)
    final = context.service.get_curve_bundle(context.target, context.as_of_states[-1])
    envelope_after = context.service.get_target_plot_envelope(context.target)

    assert early == context.service.get_curve_bundle(context.target, context.as_of_states[0])
    assert final == context.service.get_curve_bundle(context.target, context.as_of_states[-1])
    assert early.as_of_datetime != final.as_of_datetime
    assert envelope_before == envelope_after
