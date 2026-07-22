"""Exact version-one composite mathematics, diagnostics, lineage, and failures."""

from dataclasses import replace
from datetime import datetime

import pytest

from nem_curve_explorer.config import parse_nem_datetime
from nem_curve_explorer.curves.composite import (
    COMPOSITE_METHOD_VERSION,
    COMPOSITE_SHOCKS,
    calculate_composite,
)
from nem_curve_explorer.curves.native import (
    BaseRegionalRecord,
    SensitivityPriceRecord,
    construct_native_curve,
    point_at_shock,
)
from nem_curve_explorer.models import (
    AvailabilityBasis,
    CurveQualityStatus,
    FusionStatus,
    NativeCurve,
    PointOrigin,
    Product,
)

TARGET = parse_nem_datetime("2026-01-10 12:30")
AS_OF = parse_nem_datetime("2026-01-10 12:00")
P5_AVAILABLE = parse_nem_datetime("2026-01-10 11:40")
P30_AVAILABLE = parse_nem_datetime("2026-01-10 11:30")
P5_PRICES = {-200.0: 10.0, 200.0: 40.0, 350.0: 60.0}
P30_PRICES = {
    -500.0: -8.0,
    -200.0: 7.0,
    -100.0: 10.0,
    100.0: 16.0,
    200.0: 22.0,
    500.0: 42.0,
    1000.0: 72.0,
}
SCENARIOS = {
    Product.P5: {-200.0: "2", 200.0: "1", 350.0: "3"},
    Product.P30: {
        -500.0: "6",
        -200.0: "4",
        -100.0: "2",
        100.0: "1",
        200.0: "3",
        500.0: "5",
        1000.0: "7",
    },
}


def make_native_curve(
    product: Product,
    *,
    prices: dict[float, float] | None = None,
    vintage_id: int | None = None,
) -> NativeCurve:
    is_p5 = product is Product.P5
    source_prices = prices if prices is not None else (P5_PRICES if is_p5 else P30_PRICES)
    run = parse_nem_datetime("2026-01-10 11:35" if is_p5 else "2026-01-10 11:20")
    available = P5_AVAILABLE if is_p5 else P30_AVAILABLE
    basis = (
        AvailabilityBasis.LASTCHANGED_PROXY
        if is_p5
        else AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP
    )
    base_point_id = 100 if is_p5 else 200
    point_start = 101 if is_p5 else 201
    base = BaseRegionalRecord(
        product=product,
        run_id="P5-RUN" if is_p5 else "P30-RUN",
        run_timestamp=run,
        target_datetime=TARGET,
        region_id="NSW1",
        intervention=0,
        total_demand_mw=8900.0 if is_p5 else 8800.0,
        dispatchable_load_mw=100.0,
        base_rrp_per_mwh=20.0 if is_p5 else 12.0,
        source_id=10 if is_p5 else 30,
        source_member="p5-base.csv" if is_p5 else "p30-base.csv",
        source_row=10,
        native_point_id=base_point_id,
    )
    rows = tuple(
        SensitivityPriceRecord(
            product=product,
            run_id=base.run_id,
            run_timestamp=run,
            target_datetime=TARGET,
            region_id="NSW1",
            intervention=0,
            scenario_id=SCENARIOS[product][shock],
            mapping_version="JAN-2026",
            scenario_rrp_per_mwh=price,
            available_at=available,
            availability_basis=basis,
            source_id=20 if is_p5 else 40,
            source_member="p5-sensitivity.csv" if is_p5 else "p30-sensitivity.csv",
            source_row=50 + index,
            source_column="RRP",
            native_point_id=point_start + index,
        )
        for index, (shock, price) in enumerate(source_prices.items())
    )
    return construct_native_curve(
        vintage_id=(1 if is_p5 else 2) if vintage_id is None else vintage_id,
        base=base,
        sensitivities=rows,
        scenario_shocks={scenario: shock for shock, scenario in SCENARIOS[product].items()},
    )


def complete_curves() -> tuple[NativeCurve, NativeCurve]:
    return make_native_curve(Product.P5), make_native_curve(Product.P30)


def test_composite_has_exact_grid_coordinates_origins_method_and_gaps() -> None:
    p5, p30 = complete_curves()

    calculation = calculate_composite(p5, p30, target_datetime=TARGET, as_of_datetime=AS_OF)
    curve = calculation.curve

    assert curve.status is FusionStatus.COMPOSITE_AVAILABLE_UNCALIBRATED
    assert curve.failure_reason is None
    assert curve.method_version == "p5_anchor_p30_shape_v1"
    assert curve.method_version == COMPOSITE_METHOD_VERSION
    assert curve.support_mw == (-500.0, 1000.0)
    assert tuple(point.shock_mw for point in curve.points) == COMPOSITE_SHOCKS
    assert tuple(point.relative_price_per_mwh for point in curve.points) == pytest.approx(
        (-25.0, -10.0, -4.5, 0.0, 9.0, 20.0, 40.0, 50.0, 80.0)
    )
    assert tuple(point.absolute_requirement_mw for point in curve.points) == pytest.approx(
        (8500.0, 8800.0, 8900.0, 9000.0, 9100.0, 9200.0, 9350.0, 9500.0, 10000.0)
    )
    assert tuple(point.absolute_price_per_mwh for point in curve.points) == pytest.approx(
        (-5.0, 10.0, 15.5, 20.0, 29.0, 40.0, 60.0, 70.0, 100.0)
    )
    assert [point.shock_mw for point in curve.points if point.origin is PointOrigin.P5_DIRECT] == [
        -200.0,
        0.0,
        200.0,
        350.0,
    ]
    assert [
        point.shock_mw
        for point in curve.points
        if point.origin is PointOrigin.P30_DERIVED_ON_P5_BASE
    ] == [-500.0, -100.0, 100.0, 500.0, 1000.0]
    assert calculation.gap_minus_200 == pytest.approx(-5.0)
    assert calculation.gap_plus_200 == pytest.approx(10.0)
    assert curve.source_p5_vintage_id == 1
    assert curve.source_p30_vintage_id == 2
    assert all(point.source_p5_vintage_id == 1 for point in curve.points)
    assert all(point.source_p30_vintage_id == 2 for point in curve.points)
    assert all(point.method_version == COMPOSITE_METHOD_VERSION for point in curve.points)


@pytest.mark.parametrize(
    ("shock", "expected_relative"),
    [
        (-100.0, -2.0 + 0.5 * (-10.0 - -5.0) + 0.5 * (0.0 - 0.0)),
        (100.0, 4.0 + 0.5 * (0.0 - 0.0) + 0.5 * (20.0 - 10.0)),
        (-500.0, -10.0 + -20.0 - -5.0),
        (500.0, 40.0 + 30.0 - (10.0 + 0.5 * (30.0 - 10.0))),
        (1000.0, 40.0 + 60.0 - (10.0 + 0.5 * (30.0 - 10.0))),
    ],
)
def test_each_p30_derived_formula_matches_the_specification(
    shock: float, expected_relative: float
) -> None:
    p5, p30 = complete_curves()

    calculation = calculate_composite(p5, p30, target_datetime=TARGET, as_of_datetime=AS_OF)
    point = next(item for item in calculation.curve.points if item.shock_mw == shock)

    assert point.relative_price_per_mwh == pytest.approx(expected_relative)


def test_lineage_names_every_exact_native_point_used_by_interior_and_tail_formulas() -> None:
    p5, p30 = complete_curves()
    calculation = calculate_composite(p5, p30, target_datetime=TARGET, as_of_datetime=AS_OF)
    points = {point.shock_mw: point for point in calculation.curve.points}

    assert [(ref.native_point_id, ref.lineage_role) for ref in points[-500.0].source_points] == [
        (101, "P5_NEGATIVE_TAIL_ANCHOR"),
        (100, "P5_BASE"),
        (201, "P30_TAIL_POINT"),
        (200, "P30_BASE"),
        (202, "P30_NEGATIVE_TAIL_ANCHOR"),
    ]
    assert [(ref.native_point_id, ref.lineage_role) for ref in points[-100.0].source_points] == [
        (203, "P30_INTERIOR_POINT"),
        (200, "P30_BASE"),
        (101, "P5_LEFT_ANCHOR"),
        (100, "P5_BASE"),
        (202, "P30_LEFT_COMMON_SHOCK"),
    ]
    assert [(ref.native_point_id, ref.lineage_role) for ref in points[100.0].source_points] == [
        (204, "P30_INTERIOR_POINT"),
        (200, "P30_BASE"),
        (100, "P5_LEFT_ANCHOR"),
        (102, "P5_RIGHT_ANCHOR"),
        (205, "P30_RIGHT_COMMON_SHOCK"),
    ]
    assert [(ref.native_point_id, ref.lineage_role) for ref in points[1000.0].source_points] == [
        (103, "P5_POSITIVE_TAIL_ANCHOR"),
        (100, "P5_BASE"),
        (207, "P30_TAIL_POINT"),
        (200, "P30_BASE"),
        (205, "P30_INTERPOLATION_LEFT"),
        (206, "P30_INTERPOLATION_RIGHT"),
    ]
    for shock in (-200.0, 0.0, 200.0, 350.0):
        native = point_at_shock(p5, shock)
        assert native is not None
        assert [
            (reference.native_point_id, reference.lineage_role)
            for reference in points[shock].source_points
        ] == [(native.point_id, "P5_DIRECT")]


def test_positive_tail_interpolates_p30_at_350_only_from_observed_200_and_500_points() -> None:
    p5, p30 = complete_curves()
    calculation = calculate_composite(p5, p30, target_datetime=TARGET, as_of_datetime=AS_OF)

    for shock in (500.0, 1000.0):
        point = next(item for item in calculation.curve.points if item.shock_mw == shock)
        by_role = {
            reference.lineage_role: reference.native_point_id for reference in point.source_points
        }
        assert by_role["P30_INTERPOLATION_LEFT"] == point_at_shock(p30, 200.0).point_id  # type: ignore[union-attr]
        assert by_role["P30_INTERPOLATION_RIGHT"] == point_at_shock(p30, 500.0).point_id  # type: ignore[union-attr]
        assert all(
            reference.lineage_role != "P30_INTERPOLATED_350" for reference in point.source_points
        )


def test_non_half_hour_target_fails_before_attaching_any_p30_curve() -> None:
    p5, p30 = complete_curves()
    target = parse_nem_datetime("2026-01-10 12:35")

    calculation = calculate_composite(
        p5,
        p30,
        target_datetime=target,
        as_of_datetime=parse_nem_datetime("2026-01-10 12:30"),
    )

    assert calculation.curve.status is FusionStatus.NO_NATIVE_P30_TARGET
    assert calculation.curve.failure_reason == "no native P30 target"
    assert calculation.curve.points == ()


def test_p5_not_yet_available_is_explicit_while_p30_input_remains_unchanged() -> None:
    _, p30 = complete_curves()
    raw_points = p30.points

    calculation = calculate_composite(None, p30, target_datetime=TARGET, as_of_datetime=AS_OF)

    assert calculation.curve.status is FusionStatus.P5_NOT_YET_AVAILABLE
    assert calculation.curve.failure_reason == "P5 not yet available"
    assert calculation.curve.source_p30_vintage_id == p30.vintage_id
    assert calculation.curve.points == ()
    assert p30.points is raw_points


def test_missing_p5_anchor_fails_without_hiding_or_mutating_raw_curves() -> None:
    p5, p30 = complete_curves()
    incomplete_p5 = replace(
        p5,
        points=tuple(point for point in p5.points if point.shock_mw != 350.0),
        quality_status=CurveQualityStatus.INCOMPLETE,
        unavailable_reason="incomplete scenario set; missing shocks: 350.0",
    )
    p5_before = incomplete_p5.points
    p30_before = p30.points

    calculation = calculate_composite(
        incomplete_p5, p30, target_datetime=TARGET, as_of_datetime=AS_OF
    )

    assert calculation.curve.status is FusionStatus.MISSING_P5_ANCHOR
    assert calculation.curve.failure_reason == "missing required P5 anchor(s): 350.0"
    assert incomplete_p5.points is p5_before
    assert p30.points is p30_before
    assert len(incomplete_p5.points) == 3
    assert len(p30.points) == 8


def test_missing_p30_scenario_fails_without_substitution() -> None:
    p5, p30 = complete_curves()
    incomplete_p30 = replace(
        p30,
        points=tuple(point for point in p30.points if point.shock_mw != 1000.0),
        quality_status=CurveQualityStatus.INCOMPLETE,
        unavailable_reason="incomplete scenario set; missing shocks: 1000.0",
    )

    calculation = calculate_composite(
        p5, incomplete_p30, target_datetime=TARGET, as_of_datetime=AS_OF
    )

    assert calculation.curve.status is FusionStatus.INCOMPLETE_P30_SCENARIO_SET
    assert calculation.curve.failure_reason == "missing required P30 scenario(s): 1000.0"
    assert calculation.curve.points == ()
    assert point_at_shock(incomplete_p30, 1000.0) is None


def test_zero_price_p5_quality_failure_preserves_both_observed_curves() -> None:
    suspicious_p5 = make_native_curve(Product.P5, prices={-200.0: 0.0, 200.0: 0.0, 350.0: 0.0})
    p30 = make_native_curve(Product.P30)
    p5_points = suspicious_p5.points
    p30_points = p30.points

    calculation = calculate_composite(
        suspicious_p5, p30, target_datetime=TARGET, as_of_datetime=AS_OF
    )

    assert suspicious_p5.quality_status is CurveQualityStatus.SUSPICIOUS
    assert calculation.curve.status is FusionStatus.SOURCE_QUALITY_FAILED
    assert calculation.curve.failure_reason is not None
    assert "all three P5 scenario prices are zero" in calculation.curve.failure_reason
    assert calculation.curve.points == ()
    assert suspicious_p5.points is p5_points
    assert p30.points is p30_points
    assert len(suspicious_p5.points) == 4
    assert len(p30.points) == 8


@pytest.mark.parametrize(
    ("as_of", "expected_reason"),
    [
        (P5_AVAILABLE, "native source availability must be strictly before the selected as-of"),
        (TARGET, "as-of must be strictly before target"),
    ],
)
def test_strict_timing_equality_is_rejected(as_of: datetime, expected_reason: str) -> None:
    p5, p30 = complete_curves()

    calculation = calculate_composite(p5, p30, target_datetime=TARGET, as_of_datetime=as_of)

    assert calculation.curve.status is FusionStatus.TIMING_MISMATCH
    assert calculation.curve.failure_reason == expected_reason
    assert calculation.curve.points == ()


def test_source_available_at_target_is_never_eligible() -> None:
    p5, p30 = complete_curves()
    future_p5 = replace(p5, available_at=TARGET)

    calculation = calculate_composite(
        future_p5,
        p30,
        target_datetime=TARGET,
        as_of_datetime=parse_nem_datetime("2026-01-10 12:29:59"),
    )

    assert calculation.curve.status is FusionStatus.TIMING_MISMATCH
    assert calculation.curve.failure_reason == (
        "native source availability must be strictly before the selected as-of"
    )


def test_product_target_region_and_intervention_alignment_are_explicit_failures() -> None:
    p5, p30 = complete_curves()
    cases = (
        (replace(p5, product=Product.P30), p30),
        (replace(p5, target_datetime=parse_nem_datetime("2026-01-10 12:35")), p30),
        (replace(p5, region_id="QLD1"), p30),
        (p5, replace(p30, intervention=1)),
    )

    for invalid_p5, invalid_p30 in cases:
        calculation = calculate_composite(
            invalid_p5, invalid_p30, target_datetime=TARGET, as_of_datetime=AS_OF
        )
        assert calculation.curve.status is FusionStatus.CASE_ALIGNMENT_INVALID
        assert calculation.curve.points == ()


def test_missing_persistent_vintage_id_prevents_untraceable_composite() -> None:
    p5, p30 = complete_curves()

    calculation = calculate_composite(
        replace(p5, vintage_id=None), p30, target_datetime=TARGET, as_of_datetime=AS_OF
    )

    assert calculation.curve.status is FusionStatus.CASE_ALIGNMENT_INVALID
    assert (
        calculation.curve.failure_reason
        == "native vintage IDs are required for reproducible lineage"
    )
    assert calculation.curve.points == ()


def test_no_eligible_p30_curve_is_an_explicit_incomplete_p30_failure() -> None:
    p5, _ = complete_curves()

    calculation = calculate_composite(p5, None, target_datetime=TARGET, as_of_datetime=AS_OF)

    assert calculation.curve.status is FusionStatus.INCOMPLETE_P30_SCENARIO_SET
    assert calculation.curve.failure_reason == "no eligible native P30 curve"
    assert calculation.curve.points == ()
