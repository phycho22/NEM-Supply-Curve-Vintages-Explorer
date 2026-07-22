from __future__ import annotations

import queue
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from nem_curve_explorer.config import (
    NEM_TIMEZONE,
    SUPPORTED_REGION_IDS,
    nem_datetime,
    parse_nem_datetime,
)
from nem_curve_explorer.curves.service import TargetCapability
from nem_curve_explorer.models import (
    AvailabilityBasis,
    AxisBounds,
    BuildResult,
    BuildStatus,
    CurveAvailabilityStatus,
    CurveBundle,
    CurveDiagnostics,
    CurveQualityStatus,
    DerivedCurve,
    DerivedCurvePoint,
    ForecastReference,
    FusionStatus,
    NativeCurve,
    NativeCurvePoint,
    NativePointReference,
    PointOrigin,
    Product,
    SourceSelection,
    TargetPlotEnvelope,
)
from nem_curve_explorer.ui.app import (
    BuildEventKind,
    RegionSession,
    RegionSessionManager,
    region_id_from_label,
    region_option_label,
    run_build_worker,
)
from nem_curve_explorer.ui.curve_window import (
    ABSOLUTE_X_LABEL,
    FULL_HISTORY_NOTE,
    RELATIVE_X_LABEL,
    AxisRangeMode,
    CurveChart,
    CurveControlState,
    FixedTargetTimeline,
    ViewMode,
    absolute_axis_labels,
    composite_only_visibility,
    control_state_for_bundle,
    current_state_axis_bounds,
    forecast_reference_visibility,
    format_forecast_readout,
    plot_series_for_bundle,
    snap_slider_index,
)
from nem_curve_explorer.ui.day_window import complete_capability_rows

if TYPE_CHECKING:
    from conftest import Checked1230Database


def _selection(
    product: Product,
    *,
    available: bool,
    as_of,
    reason: str,
) -> SourceSelection:
    return SourceSelection(
        product=product,
        availability_status=(
            CurveAvailabilityStatus.AVAILABLE
            if available
            else (
                CurveAvailabilityStatus.P5_NOT_YET_AVAILABLE
                if product is Product.P5
                else CurveAvailabilityStatus.NO_NATIVE_P30_TARGET
            )
        ),
        vintage_id=(10 if product is Product.P5 else 30) if available else None,
        available_at=as_of - timedelta(minutes=2) if available else None,
        availability_basis=(
            (
                AvailabilityBasis.LASTCHANGED_PROXY
                if product is Product.P5
                else AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP
            )
            if available
            else None
        ),
        run_id=f"{product}-run" if available else None,
        source_age_seconds=120 if available else None,
        unavailable_reason=None if available else reason,
    )


def _native_curve(product: Product, target, as_of) -> NativeCurve:
    vintage_id = 10 if product is Product.P5 else 30
    base = 8950.0 if product is Product.P5 else 8900.0
    rrp = 20.0 if product is Product.P5 else 12.0
    origin = PointOrigin.P5_DIRECT if product is Product.P5 else PointOrigin.P30_DIRECT
    points = tuple(
        NativeCurvePoint(
            point_id=vintage_id * 10 + ordinal,
            vintage_id=vintage_id,
            scenario_id=None if shock == 0.0 else str(ordinal),
            shock_mw=shock,
            absolute_requirement_mw=base + shock,
            price_per_mwh=price,
            relative_price_per_mwh=price - rrp,
            is_base=shock == 0.0,
            origin=origin,
            quality_status=CurveQualityStatus.VALID,
            source_id=1,
            source_member="fixture.csv",
            source_row=ordinal + 2,
            source_column="RRP",
            source_point_key=f"{product}:{shock}",
        )
        for ordinal, (shock, price) in enumerate(((-200.0, rrp - 5), (0.0, rrp), (200.0, rrp + 8)))
    )
    return NativeCurve(
        vintage_id=vintage_id,
        product=product,
        target_datetime=target,
        available_at=as_of - timedelta(minutes=2),
        availability_basis=(
            AvailabilityBasis.LASTCHANGED_PROXY
            if product is Product.P5
            else AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP
        ),
        run_id=f"{product}-run",
        run_timestamp=as_of - timedelta(minutes=5),
        region_id="NSW1",
        intervention=0,
        base_requirement_mw=base,
        base_rrp_per_mwh=rrp,
        points=points,
        quality_status=CurveQualityStatus.VALID,
        unavailable_reason=None,
        base_source_id=1,
        sensitivity_source_id=2,
        timing_warning=(
            "P5 LASTCHANGED is an availability proxy" if product is Product.P5 else None
        ),
    )


def _forecast_reference(curve: NativeCurve) -> ForecastReference:
    base_point = next(point for point in curve.points if point.is_base)
    assert curve.vintage_id is not None
    assert base_point.point_id is not None
    assert curve.base_requirement_mw is not None
    assert curve.base_rrp_per_mwh is not None
    return ForecastReference(
        product=curve.product,
        requirement_mw=curve.base_requirement_mw,
        price_per_mwh=curve.base_rrp_per_mwh,
        delta_mw=0.0,
        native_curve_point_id=base_point.point_id,
        source_vintage_id=curve.vintage_id,
        source_available_at=curve.available_at,
        availability_basis=curve.availability_basis,
        run_or_case_id=curve.run_id,
        quality_status=curve.quality_status,
    )


def _bundle(
    *,
    p5: bool = True,
    p30: bool = True,
    composite: bool = True,
    target=None,
) -> CurveBundle:
    target = target or nem_datetime(date(2026, 1, 10)).replace(hour=12, minute=30)
    as_of = target - timedelta(minutes=10)
    p5_curve = _native_curve(Product.P5, target, as_of) if p5 else None
    p30_curve = _native_curve(Product.P30, target, as_of) if p30 else None
    if composite:
        derived_points = (
            DerivedCurvePoint(
                point_id=1,
                ordinal=0,
                shock_mw=-100.0,
                absolute_requirement_mw=8850.0,
                absolute_price_per_mwh=17.0,
                relative_price_per_mwh=-3.0,
                origin=PointOrigin.P30_DERIVED_ON_P5_BASE,
                source_p5_vintage_id=10,
                source_p30_vintage_id=30,
                source_points=(
                    NativePointReference(100, "P5_LEFT_ANCHOR"),
                    NativePointReference(300, "P30_SHAPE"),
                ),
                method_version="p5_anchor_p30_shape_v1",
            ),
        )
        status = FusionStatus.COMPOSITE_AVAILABLE_UNCALIBRATED
        reason = None
    else:
        derived_points = ()
        status = (
            FusionStatus.P5_NOT_YET_AVAILABLE
            if not p5
            else (
                FusionStatus.NO_NATIVE_P30_TARGET if not p30 else FusionStatus.SOURCE_QUALITY_FAILED
            )
        )
        reason = (
            "P5 not yet available"
            if not p5
            else (
                "no native P30 target"
                if not p30
                else "zero P5 scenario prices against a non-zero base RRP"
            )
        )
    return CurveBundle(
        target_datetime=target,
        as_of_datetime=as_of,
        minutes_to_target=10.0,
        target_p30_compatible=p30,
        region_id="NSW1",
        p5_selection=_selection(
            Product.P5,
            available=p5,
            as_of=as_of,
            reason="P5 not yet available",
        ),
        p30_selection=_selection(
            Product.P30,
            available=p30,
            as_of=as_of,
            reason="no native P30 target",
        ),
        p5_curve=p5_curve,
        p30_curve=p30_curve,
        composite_curve=DerivedCurve(
            derived_curve_id=1 if composite else None,
            method_version="p5_anchor_p30_shape_v1",
            status=status,
            failure_reason=reason,
            source_p5_vintage_id=10 if p5 else None,
            source_p30_vintage_id=30 if p30 else None,
            points=derived_points,
            support_mw=(-100.0, -100.0) if composite else None,
        ),
        diagnostics=CurveDiagnostics(
            p5_p30_gap_minus_200=-4.0 if p5 and p30 else None,
            p5_p30_gap_plus_200=11.0 if p5 and p30 else None,
            p5_complete=p5,
            p30_complete=p30,
            timing_warnings=("P5 LASTCHANGED is an availability proxy",) if p5 else (),
            source_quality_messages=(),
        ),
        p5_forecast_reference=(_forecast_reference(p5_curve) if p5_curve is not None else None),
        p30_forecast_reference=(_forecast_reference(p30_curve) if p30_curve is not None else None),
        p5_forecast_reference_unavailable_reason=(
            None if p5_curve is not None else "P5 not yet available"
        ),
        p30_forecast_reference_unavailable_reason=(
            None if p30_curve is not None else "no native P30 target"
        ),
    )


def _envelope(target=None) -> TargetPlotEnvelope:
    target = target or nem_datetime(date(2026, 1, 10)).replace(hour=12, minute=30)
    return TargetPlotEnvelope(
        target_datetime=target,
        absolute_bounds=AxisBounds(8000.0, 10000.0, -100.0, 150.0),
        relative_bounds=AxisBounds(-600.0, 1100.0, -80.0, 140.0),
        asof_state_count=285,
        distinct_p5_vintage_count=12,
        distinct_p30_vintage_count=48,
        successful_composite_count=100,
        composite_method_version="p5_anchor_p30_shape_v1",
        scope="exact_target_referenced_asof_history",
    )


def _chart(envelope=None):
    figure = Figure(figsize=(5.0, 3.0))
    canvas = FigureCanvasAgg(figure)
    axes = figure.add_subplot(111)
    chart = CurveChart(axes, canvas, envelope or _envelope())
    return figure, axes, canvas, chart


def test_before_p5_only_p30_control_is_enabled() -> None:
    bundle = _bundle(p5=False, p30=True, composite=False)
    state = control_state_for_bundle(bundle)

    assert state.p30.enabled and state.p30.selected
    assert not state.p5.enabled and not state.p5.selected
    assert state.p5.unavailable_reason == "P5 not yet available"
    assert not state.composite.enabled
    assert state.composite.unavailable_reason == "P5 not yet available"


def test_non_half_hour_disables_p30_and_composite_with_exact_reason() -> None:
    target = nem_datetime(date(2026, 1, 10)).replace(hour=12, minute=35)
    state = control_state_for_bundle(_bundle(p5=True, p30=False, composite=False, target=target))

    assert state.p5.enabled and state.p5.selected
    assert not state.p30.enabled
    assert state.p30.unavailable_reason == "no native P30 target"
    assert not state.composite.enabled
    assert state.composite.unavailable_reason == "no native P30 target"


def test_composite_only_changes_visibility_not_bundle_or_availability() -> None:
    bundle = _bundle()
    initial = control_state_for_bundle(bundle)
    changed = composite_only_visibility(initial)

    assert changed.p5.enabled and not changed.p5.selected
    assert changed.p30.enabled and not changed.p30.selected
    assert changed.composite.enabled and changed.composite.selected
    assert bundle.p5_curve is not None
    assert bundle.p30_curve is not None
    assert len(bundle.composite_curve.points) == 1
    restored = changed.with_selection("p5", True).with_selection("p30", True)
    assert restored.p5.selected and restored.p30.selected and restored.composite.selected


def test_absolute_default_and_relative_native_coordinates() -> None:
    bundle = _bundle()
    absolute = plot_series_for_bundle(bundle)
    relative = plot_series_for_bundle(bundle, ViewMode.RELATIVE)

    p5_absolute = absolute[0].points[0]
    p5_relative = relative[0].points[0]
    p30_relative = relative[1].points[0]
    assert p5_absolute.x == pytest.approx(8750.0)
    assert p5_absolute.y == pytest.approx(15.0)
    assert p5_relative.x == pytest.approx(-200.0)
    assert p5_relative.y == pytest.approx(-5.0)
    assert p30_relative.x == pytest.approx(-200.0)
    assert p30_relative.y == pytest.approx(-5.0)
    assert relative[2].points[0].source_point_ids == (100, 300)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [(-3.0, 0), (0.49, 0), (0.5, 1), (1.6, 2), (999, 3)],
)
def test_slider_index_snaps_and_clamps(raw: float, expected: int) -> None:
    assert snap_slider_index(raw, 4) == expected


def test_fixed_target_timeline_never_changes_target_or_accepts_future_state() -> None:
    target = nem_datetime(date(2026, 1, 10)).replace(hour=12, minute=30)
    states = (target - timedelta(minutes=10), target - timedelta(seconds=1))
    timeline = FixedTargetTimeline(target, states)

    assert timeline.initial_index == 1
    assert timeline.state_at(0.2) == states[0]
    assert timeline.state_at(1.0) == states[1]
    assert timeline.target_datetime == target
    with pytest.raises(ValueError, match="strictly before"):
        FixedTargetTimeline(target, (target,))


def test_day_rows_always_include_288_and_unambiguous_final_interval() -> None:
    delivery_date = date(2026, 1, 10)
    first = nem_datetime(delivery_date).replace(minute=5)
    rows = complete_capability_rows(
        delivery_date,
        (TargetCapability(first, "P5 only", "no native P30 target"),),
    )

    assert len(rows) == 288
    assert rows[0].text == "00:05  P5 only — no native P30 target"
    assert rows[-1].text.startswith("2026-01-11 00:00 (final interval)")
    assert rows[-1].target_datetime.tzinfo == NEM_TIMEZONE


def test_launcher_region_labels_cover_every_state_and_explain_act() -> None:
    labels = tuple(region_option_label(region_id) for region_id in SUPPORTED_REGION_IDS)

    assert len(labels) == 5
    assert "includes ACT" in labels[0]
    assert tuple(region_id_from_label(label) for label in labels) == SUPPORTED_REGION_IDS


def test_region_session_switches_service_and_builder_as_one_fixed_pair() -> None:
    class Service:
        def __init__(self, region_id: str) -> None:
            self.region_id = region_id

    def build_nsw(_day: date):
        return None

    created: list[str] = []

    def factory(region_id: str) -> RegionSession:
        created.append(region_id)

        def build_region(_day: date):
            return region_id

        return RegionSession(Service(region_id), build_region)  # type: ignore[arg-type]

    original = RegionSession(Service("NSW1"), build_nsw)  # type: ignore[arg-type]
    sessions = RegionSessionManager("NSW1", original, factory)
    queensland = sessions.select("qld1")

    assert sessions.region_id == "QLD1"
    assert queensland.service.region_id == "QLD1"
    assert queensland.build_day(date(2026, 1, 10)) == "QLD1"
    assert created == ["QLD1"]
    # An already-open window holding the original service cannot change region.
    assert original.service.region_id == "NSW1"


def test_region_session_rejects_cross_region_service_pair() -> None:
    class Service:
        def __init__(self, region_id: str) -> None:
            self.region_id = region_id

    initial = RegionSession(Service("NSW1"), lambda _day: None)  # type: ignore[arg-type]
    sessions = RegionSessionManager(
        "NSW1",
        initial,
        lambda _region: RegionSession(  # type: ignore[arg-type]
            Service("VIC1"),
            lambda _day: None,
        ),
    )

    with pytest.raises(ValueError, match="Region session mismatch"):
        sessions.select("QLD1")
    assert sessions.region_id == "NSW1"
    assert sessions.session is initial


def test_absolute_axis_labels_follow_selected_region() -> None:
    assert absolute_axis_labels("NSW1") == (
        ABSOLUTE_X_LABEL,
        "Forecast NSW regional price ($/MWh)",
    )
    assert absolute_axis_labels("SA1") == (
        "Forecast SA1 regional requirement under scenario (MW)",
        "Forecast SA1 regional price ($/MWh)",
    )


def _update_chart(
    chart: CurveChart,
    bundle: CurveBundle,
    controls: CurveControlState | None = None,
    view_mode: ViewMode = ViewMode.ABSOLUTE,
    axis_range_mode: AxisRangeMode = AxisRangeMode.FULL_TARGET_HISTORY,
    *,
    reset_axes: bool = False,
) -> CurveControlState:
    controls = controls or control_state_for_bundle(bundle)
    chart.update(
        plot_series_for_bundle(bundle, view_mode),
        controls,
        view_mode,
        axis_range_mode=axis_range_mode,
        p5_reference=bundle.p5_forecast_reference,
        p30_reference=bundle.p30_forecast_reference,
        reset_axes=reset_axes,
    )
    return controls


def test_full_target_history_is_default_and_stable_across_slider_states() -> None:
    _, axes, _, chart = _chart()
    assert AxisRangeMode.FULL_TARGET_HISTORY.value == "Full target history"
    first = _bundle()
    controls = _update_chart(chart, first)
    initial_limits = axes.get_xlim(), axes.get_ylim()

    assert initial_limits == (
        (_envelope().absolute_bounds.x_min, _envelope().absolute_bounds.x_max),
        (_envelope().absolute_bounds.y_min, _envelope().absolute_bounds.y_max),
    )
    assert first.p5_curve is not None
    later_p5 = replace(
        first.p5_curve,
        points=tuple(
            replace(
                point,
                absolute_requirement_mw=point.absolute_requirement_mw + 500.0,
                price_per_mwh=point.price_per_mwh - 50.0,
            )
            for point in first.p5_curve.points
        ),
    )
    later = replace(
        first,
        as_of_datetime=first.as_of_datetime + timedelta(minutes=5),
        p5_curve=later_p5,
        p5_forecast_reference=replace(
            first.p5_forecast_reference,
            requirement_mw=9450.0,
            price_per_mwh=-30.0,
        ),
    )
    _update_chart(chart, later, controls)

    assert (axes.get_xlim(), axes.get_ylim()) == initial_limits


def test_full_history_limits_ignore_series_visibility_changes() -> None:
    _, axes, _, chart = _chart()
    bundle = _bundle()
    controls = _update_chart(chart, bundle)
    initial_limits = axes.get_xlim(), axes.get_ylim()

    for key in ("p5", "p30", "composite"):
        controls = controls.with_selection(key, False)
        _update_chart(chart, bundle, controls)
        assert (axes.get_xlim(), axes.get_ylim()) == initial_limits


def test_absolute_and_relative_views_use_their_distinct_history_envelopes() -> None:
    _, axes, _, chart = _chart()
    bundle = _bundle()
    controls = _update_chart(chart, bundle)
    assert axes.get_xlabel() == ABSOLUTE_X_LABEL
    assert axes.get_xlim() == (8000.0, 10000.0)
    assert axes.get_ylim() == (-100.0, 150.0)

    _update_chart(chart, bundle, controls, ViewMode.RELATIVE)
    assert axes.get_xlabel() == RELATIVE_X_LABEL
    assert axes.get_xlim() == (-600.0, 1100.0)
    assert axes.get_ylim() == (-80.0, 140.0)


def test_current_state_bounds_use_only_currently_drawable_data() -> None:
    _, axes, _, chart = _chart()
    bundle = _bundle()
    controls = control_state_for_bundle(bundle)
    controls = controls.with_selection("p30", False).with_selection("composite", False)
    series = plot_series_for_bundle(bundle)
    expected = current_state_axis_bounds(
        series,
        controls,
        ViewMode.ABSOLUTE,
        bundle.p5_forecast_reference,
        bundle.p30_forecast_reference,
    )
    _update_chart(
        chart,
        bundle,
        controls,
        axis_range_mode=AxisRangeMode.CURRENT_STATE,
    )

    assert axes.get_xlim() == pytest.approx((expected.x_min, expected.x_max))
    assert axes.get_ylim() == pytest.approx((expected.y_min, expected.y_max))
    assert axes.get_xlim()[1] < 9200.0


def test_guides_do_not_influence_current_state_bounds_and_reset_restores() -> None:
    _, axes, _, chart = _chart()
    bundle = _bundle()
    controls = _update_chart(
        chart,
        bundle,
        axis_range_mode=AxisRangeMode.CURRENT_STATE,
    )
    expected = axes.get_xlim(), axes.get_ylim()
    chart.forecast_artists["p5"].demand_line.set_xdata((1_000_000.0,) * 2)
    chart.forecast_artists["p5"].price_guide.set_ydata((-1_000_000.0,) * 2)
    axes.set_xlim(1.0, 2.0)
    axes.set_ylim(3.0, 4.0)

    _update_chart(
        chart,
        bundle,
        controls,
        axis_range_mode=AxisRangeMode.CURRENT_STATE,
    )
    assert axes.get_xlim() == (1.0, 2.0)
    assert axes.get_ylim() == (3.0, 4.0)
    chart.reset_axes()
    assert axes.get_xlim() == pytest.approx(expected[0])
    assert axes.get_ylim() == pytest.approx(expected[1])


def test_full_history_reset_restores_envelope_after_manual_zoom() -> None:
    _, axes, _, chart = _chart()
    _update_chart(chart, _bundle())
    axes.set_xlim(8500.0, 9000.0)
    axes.set_ylim(0.0, 25.0)

    chart.reset_axes()

    assert axes.get_xlim() == (8000.0, 10000.0)
    assert axes.get_ylim() == (-100.0, 150.0)


def test_slider_update_reuses_figure_axes_curves_and_reference_artists() -> None:
    figure, axes, _, chart = _chart()
    figure_id = id(figure)
    axes_id = id(axes)
    artist_ids = chart.artist_ids
    bundle = _bundle()
    controls = _update_chart(chart, bundle)
    moved = replace(
        bundle,
        p5_forecast_reference=replace(
            bundle.p5_forecast_reference,
            requirement_mw=8960.0,
            price_per_mwh=21.5,
        ),
    )
    _update_chart(chart, moved, controls)

    assert id(figure) == figure_id
    assert id(chart.axes) == axes_id
    assert chart.artist_ids == artist_ids
    assert tuple(chart.forecast_artists["p5"].base_marker.get_xdata()) == (8960.0,)
    assert tuple(chart.forecast_artists["p5"].base_marker.get_ydata()) == (21.5,)


def test_forecast_reference_artists_have_correct_orientation_and_bases() -> None:
    _, _, _, chart = _chart()
    bundle = _bundle()
    _update_chart(chart, bundle)
    p5_artists = chart.forecast_artists["p5"]
    p30_artists = chart.forecast_artists["p30"]

    assert tuple(p5_artists.demand_line.get_xdata()) == (8950.0, 8950.0)
    assert tuple(p5_artists.price_guide.get_ydata()) == (20.0, 20.0)
    assert tuple(p5_artists.base_marker.get_xdata()) == (8950.0,)
    assert tuple(p5_artists.base_marker.get_ydata()) == (20.0,)
    assert tuple(p30_artists.demand_line.get_xdata()) == (8900.0, 8900.0)
    assert tuple(p30_artists.price_guide.get_ydata()) == (12.0, 12.0)


def test_composite_only_keeps_only_p5_anchor_forecast_reference() -> None:
    _, _, _, chart = _chart()
    bundle = _bundle()
    controls = composite_only_visibility(control_state_for_bundle(bundle))
    visibility = forecast_reference_visibility(
        controls,
        ViewMode.ABSOLUTE,
        bundle.p5_forecast_reference,
        bundle.p30_forecast_reference,
    )
    _update_chart(chart, bundle, controls)

    assert visibility.p5 and not visibility.p30
    assert chart.forecast_artists["p5"].base_marker.get_visible()
    assert not chart.forecast_artists["p30"].base_marker.get_visible()
    assert not chart.lines["p5"].get_visible()
    assert chart.lines["composite"].get_visible()


def test_native_reference_visibility_follows_raw_controls() -> None:
    _, _, _, chart = _chart()
    bundle = _bundle()
    controls = control_state_for_bundle(bundle).with_selection("p30", False)
    _update_chart(chart, bundle, controls)
    assert not chart.forecast_artists["p30"].demand_line.get_visible()
    assert chart.forecast_artists["p5"].demand_line.get_visible()

    controls = controls.with_selection("p5", False).with_selection("composite", False)
    _update_chart(chart, bundle, controls)
    assert not chart.forecast_artists["p5"].demand_line.get_visible()


def test_p30_only_and_non_half_hour_reference_visibility() -> None:
    _, _, _, chart = _chart()
    p30_only = _bundle(p5=False, p30=True, composite=False)
    _update_chart(chart, p30_only)
    assert not chart.forecast_artists["p5"].base_marker.get_visible()
    assert chart.forecast_artists["p30"].base_marker.get_visible()

    non_half_hour = _bundle(
        p5=True,
        p30=False,
        composite=False,
        target=nem_datetime(date(2026, 1, 10)).replace(hour=12, minute=35),
    )
    _update_chart(chart, non_half_hour)
    assert chart.forecast_artists["p5"].base_marker.get_visible()
    assert not chart.forecast_artists["p30"].base_marker.get_visible()


def test_relative_view_uses_one_zero_pair_and_no_absolute_price_guides() -> None:
    _, _, _, chart = _chart()
    bundle = _bundle()
    controls = _update_chart(chart, bundle, view_mode=ViewMode.RELATIVE)

    for key in ("p5", "p30"):
        artists = chart.forecast_artists[key]
        assert not artists.demand_line.get_visible()
        assert not artists.price_guide.get_visible()
        assert not artists.base_marker.get_visible()
    assert chart.relative_zero_vertical.get_visible()
    assert chart.relative_zero_horizontal.get_visible()
    assert forecast_reference_visibility(
        controls,
        ViewMode.RELATIVE,
        bundle.p5_forecast_reference,
        bundle.p30_forecast_reference,
    ).relative_zero
    readout = format_forecast_readout(bundle)
    assert "20.00000 $/MWh at 8,950.00 MW" in readout
    assert "12.00000 $/MWh at 8,900.00 MW" in readout


def test_guides_are_excluded_from_main_three_series_legend() -> None:
    _, axes, _, chart = _chart()
    _update_chart(chart, _bundle())
    legend = axes.get_legend()
    assert legend is not None
    assert tuple(text.get_text() for text in legend.get_texts()) == (
        "P5 observed",
        "P30 observed",
        "Composite derived",
    )


def test_base_marker_is_queryable_with_native_point_provenance() -> None:
    _, axes, canvas, chart = _chart()
    bundle = _bundle()
    controls = composite_only_visibility(control_state_for_bundle(bundle))
    _update_chart(chart, bundle, controls)
    canvas.draw()
    display_x, display_y = axes.transData.transform((8950.0, 20.0))

    point = chart.nearest_visible_point(display_x, display_y)

    assert point is not None
    assert point.series == "p5"
    assert point.shock_mw == 0.0
    assert point.source_vintage_ids == (10,)
    assert point.source_point_ids == (101,)


def test_forecast_readout_uses_explicit_reasons_and_no_third_forecast() -> None:
    before_p5 = _bundle(p5=False, p30=True, composite=False)
    text = format_forecast_readout(before_p5)
    assert "P5: P5 not yet available" in text
    assert "P30: 12.00000 $/MWh at 8,900.00 MW" in text
    assert "Composite anchor: P5 not yet available" in text

    non_half_hour = _bundle(
        p5=True,
        p30=False,
        composite=False,
        target=nem_datetime(date(2026, 1, 10)).replace(hour=12, minute=35),
    )
    text = format_forecast_readout(non_half_hour)
    assert "P30: no native P30 target" in text
    assert "Composite anchor: P5 base forecast" in text
    assert text.count("Composite anchor:") == 1


def test_checked_final_forecast_readout_uses_official_fixture_values(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    bundle = context.service.get_curve_bundle(
        context.target, parse_nem_datetime("2026-01-10 12:29:59")
    )

    text = format_forecast_readout(bundle)

    assert "P5: 20.44894 $/MWh at 8,957.75 MW" in text
    assert "P30: 12.18288 $/MWh at 8,924.35 MW" in text
    assert "Composite anchor: P5 base forecast" in text

    quality_failure = context.service.get_curve_bundle(
        context.target, parse_nem_datetime("2026-01-10 11:35:00")
    )
    _, _, _, chart = _chart(context.service.get_target_plot_envelope(context.target))
    controls = _update_chart(chart, quality_failure)
    assert controls.p5.enabled and controls.p30.enabled
    assert not controls.composite.enabled
    assert chart.forecast_artists["p5"].base_marker.get_visible()
    assert chart.forecast_artists["p30"].base_marker.get_visible()


def test_full_history_context_note_is_explicit_about_later_vintages() -> None:
    assert "full target history" in FULL_HISTORY_NOTE
    assert "later vintages" in FULL_HISTORY_NOTE
    assert "curve data remain as-of correct" in FULL_HISTORY_NOTE


def test_background_worker_returns_build_events_without_tk_calls(
    tmp_path: Path,
) -> None:
    delivery_date = date(2026, 1, 10)
    result = BuildResult(
        delivery_date=delivery_date,
        region_id="NSW1",
        derived_source_start=date(2026, 1, 9),
        derived_source_end=delivery_date,
        source_file_count=8,
        source_member_count=8,
        source_record_count=100,
        target_count=288,
        p5_vintage_count=12,
        p30_vintage_count=48,
        native_point_count=100,
        as_of_state_count=10,
        composite_available_count=5,
        fusion_failure_count=5,
        warning_count=1,
        rejection_count=0,
        manifest_path=tmp_path / "manifest.json",
        database_path=tmp_path / "curves.sqlite3",
        status=BuildStatus.SUCCESS,
        summary="fixture build succeeded",
    )
    events = queue.Queue()

    def build(day: date) -> BuildResult:
        assert day == delivery_date
        return result

    run_build_worker(build, delivery_date, events)

    started = events.get_nowait()
    finished = events.get_nowait()
    assert started.kind is BuildEventKind.STARTED
    assert finished.kind is BuildEventKind.FINISHED
    assert finished.result is result


def test_background_worker_preserves_failure() -> None:
    events = queue.Queue()

    def fail(_day: date) -> BuildResult:
        raise RuntimeError("official archive unavailable")

    run_build_worker(fail, date(2026, 1, 10), events)

    assert events.get_nowait().kind is BuildEventKind.STARTED
    failed = events.get_nowait()
    assert failed.kind is BuildEventKind.FAILED
    assert isinstance(failed.error, RuntimeError)
    assert "official archive unavailable" in failed.message


def test_background_worker_queues_builder_phase_progress_and_restores_hook() -> None:
    delivery_date = date(2026, 1, 10)
    result = BuildResult(
        delivery_date=delivery_date,
        region_id="NSW1",
        derived_source_start=date(2026, 1, 9),
        derived_source_end=delivery_date,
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
        warning_count=0,
        rejection_count=0,
        manifest_path=Path("manifest.json"),
        database_path=Path("curves.sqlite3"),
        status=BuildStatus.SUCCESS,
        summary="progress fixture succeeded",
    )
    forwarded: list[str] = []
    original_progress = forwarded.append

    class ProgressBuilder:
        def __init__(self) -> None:
            self.progress = original_progress

        def build_day(self, day: date) -> BuildResult:
            assert day == delivery_date
            assert callable(self.progress)
            self.progress("Phase 4/16: downloading only missing official archives.")
            return result

    builder = ProgressBuilder()
    events = queue.Queue()

    run_build_worker(builder.build_day, delivery_date, events)

    emitted = [events.get_nowait(), events.get_nowait(), events.get_nowait()]
    assert [event.kind for event in emitted] == [
        BuildEventKind.STARTED,
        BuildEventKind.PROGRESS,
        BuildEventKind.FINISHED,
    ]
    assert emitted[1].message.startswith("Phase 4/16")
    assert forwarded == [emitted[1].message]
    assert builder.progress is original_progress
