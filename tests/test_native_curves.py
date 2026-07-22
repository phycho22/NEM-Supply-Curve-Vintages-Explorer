"""Native P5 and P30 curves retain their own observed bases and source shape."""

from dataclasses import replace
from datetime import datetime
from math import nan

import pytest

from nem_curve_explorer.config import parse_nem_datetime
from nem_curve_explorer.curves.native import (
    EXPECTED_SHOCKS,
    BaseRegionalRecord,
    SensitivityPriceRecord,
    construct_native_curve,
    point_at_shock,
)
from nem_curve_explorer.models import (
    AvailabilityBasis,
    CurveQualityStatus,
    NativeCurve,
    PointOrigin,
    Product,
)

TARGET = parse_nem_datetime("2026-01-10 12:30")
RUN = parse_nem_datetime("2026-01-10 11:35")
AVAILABLE = parse_nem_datetime("2026-01-10 11:37:42")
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


def base_record(
    product: Product,
    *,
    total_demand: float | None,
    dispatchable_load: float | None,
    base_rrp: float | None,
    region: str = "NSW1",
    intervention: int = 0,
) -> BaseRegionalRecord:
    return BaseRegionalRecord(
        product=product,
        run_id="RUN-1",
        run_timestamp=RUN,
        target_datetime=TARGET,
        region_id=region,
        intervention=intervention,
        total_demand_mw=total_demand,
        dispatchable_load_mw=dispatchable_load,
        base_rrp_per_mwh=base_rrp,
        source_id=10,
        source_member="base.csv",
        source_row=17,
        rrp_source_id=12,
        rrp_source_member="price.csv",
        rrp_source_row=19,
        native_point_id=100 if product is Product.P5 else 200,
    )


def sensitivity_rows(
    product: Product,
    prices: dict[float, float | None],
    *,
    available_at: datetime = AVAILABLE,
    availability_basis: AvailabilityBasis | None = None,
) -> tuple[SensitivityPriceRecord, ...]:
    basis = availability_basis or (
        AvailabilityBasis.LASTCHANGED_PROXY
        if product is Product.P5
        else AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP
    )
    point_start = 101 if product is Product.P5 else 201
    return tuple(
        SensitivityPriceRecord(
            product=product,
            run_id="RUN-1",
            run_timestamp=RUN,
            target_datetime=TARGET,
            region_id="NSW1",
            intervention=0,
            scenario_id=SCENARIOS[product][shock],
            mapping_version="JAN-2026",
            scenario_rrp_per_mwh=prices[shock],
            available_at=available_at,
            availability_basis=basis,
            source_id=20,
            source_member="sensitivity.csv",
            source_row=300 + index,
            source_column="RRP",
            native_point_id=point_start + index,
        )
        for index, shock in enumerate(prices)
    )


def make_curve(
    product: Product,
    prices: dict[float, float | None],
    *,
    total_demand: float,
    dispatchable_load: float,
    base_rrp: float,
) -> NativeCurve:
    return construct_native_curve(
        vintage_id=1 if product is Product.P5 else 2,
        base=base_record(
            product,
            total_demand=total_demand,
            dispatchable_load=dispatchable_load,
            base_rrp=base_rrp,
        ),
        sensitivities=sensitivity_rows(product, prices),
        scenario_shocks={scenario: shock for shock, scenario in SCENARIOS[product].items()},
    )


def test_p5_native_curve_uses_total_demand_plus_dispatchable_load_and_own_rrp() -> None:
    prices = {-200.0: 12.0, 200.0: 31.5, 350.0: 55.0}
    curve = make_curve(
        Product.P5,
        prices,
        total_demand=8950.0,
        dispatchable_load=7.75,
        base_rrp=20.44894,
    )

    assert curve.quality_status is CurveQualityStatus.VALID
    assert curve.base_requirement_mw == pytest.approx(8957.75)
    assert curve.base_rrp_per_mwh == pytest.approx(20.44894)
    assert tuple(point.shock_mw for point in curve.points) == (-200.0, 0.0, 200.0, 350.0)
    assert len(curve.points) == 4
    assert curve.support_mw == (-200.0, 350.0)
    minus_200 = point_at_shock(curve, -200.0)
    assert minus_200 is not None
    assert minus_200.absolute_requirement_mw == pytest.approx(8757.75)
    assert minus_200.price_per_mwh == pytest.approx(12.0)
    assert minus_200.relative_price_per_mwh == pytest.approx(12.0 - 20.44894)
    assert minus_200.origin is PointOrigin.P5_DIRECT
    base = point_at_shock(curve, 0.0)
    assert base is not None
    assert base.is_base
    assert base.source_id == 12
    assert base.source_member == "price.csv"
    assert base.source_row == 19
    assert base.relative_price_per_mwh == 0.0
    assert curve.available_at == AVAILABLE
    assert curve.availability_basis is AvailabilityBasis.LASTCHANGED_PROXY
    assert curve.timing_warning is not None
    assert "proxy" in curve.timing_warning


def test_p30_native_curve_retains_p30_base_and_is_not_reanchored_to_p5() -> None:
    p30_prices = {
        -500.0: -8.0,
        -200.0: 7.0,
        -100.0: 10.0,
        100.0: 16.0,
        200.0: 22.0,
        500.0: 42.0,
        1000.0: 72.0,
    }
    curve = make_curve(
        Product.P30,
        p30_prices,
        total_demand=8800.0,
        dispatchable_load=124.35,
        base_rrp=12.18288,
    )

    assert curve.base_requirement_mw == pytest.approx(8924.35)
    assert curve.base_rrp_per_mwh == pytest.approx(12.18288)
    assert len(curve.points) == 8
    assert curve.support_mw == (-500.0, 1000.0)
    assert tuple(point.shock_mw for point in curve.points) == (
        -500.0,
        -200.0,
        -100.0,
        0.0,
        100.0,
        200.0,
        500.0,
        1000.0,
    )
    plus_200 = point_at_shock(curve, 200.0)
    assert plus_200 is not None
    assert plus_200.absolute_requirement_mw == pytest.approx(9124.35)
    assert plus_200.relative_price_per_mwh == pytest.approx(22.0 - 12.18288)
    assert plus_200.origin is PointOrigin.P30_DIRECT
    assert curve.availability_basis is AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP
    assert curve.timing_warning is None


def test_native_curve_preserves_negative_non_monotone_observations_without_extrapolation() -> None:
    prices = {-200.0: 45.0, 200.0: -75.25, 350.0: 12.0}
    curve = make_curve(
        Product.P5,
        prices,
        total_demand=8000.0,
        dispatchable_load=0.0,
        base_rrp=-10.0,
    )

    assert tuple(point.price_per_mwh for point in curve.points) == (45.0, -10.0, -75.25, 12.0)
    assert tuple(point.shock_mw for point in curve.points) == (-200.0, 0.0, 200.0, 350.0)
    assert point_at_shock(curve, -201.0) is None
    assert point_at_shock(curve, 351.0) is None


def test_missing_scenario_remains_an_explicit_incomplete_curve() -> None:
    prices = {-200.0: 12.0, 200.0: 31.5}
    curve = make_curve(
        Product.P5,
        prices,
        total_demand=8950.0,
        dispatchable_load=7.75,
        base_rrp=20.44894,
    )

    assert curve.quality_status is CurveQualityStatus.INCOMPLETE
    assert tuple(point.shock_mw for point in curve.points) == (-200.0, 0.0, 200.0)
    assert curve.unavailable_reason == "incomplete scenario set; missing shocks: 350.0"


def test_three_zero_p5_scenario_prices_are_retained_and_marked_suspicious() -> None:
    curve = make_curve(
        Product.P5,
        {-200.0: 0.0, 200.0: 0.0, 350.0: 0.0},
        total_demand=8950.0,
        dispatchable_load=7.75,
        base_rrp=20.44894,
    )

    assert curve.quality_status is CurveQualityStatus.SUSPICIOUS
    assert len(curve.points) == 4
    assert [point.price_per_mwh for point in curve.points if not point.is_base] == [0.0, 0.0, 0.0]
    assert curve.unavailable_reason is not None
    assert (
        "all three P5 scenario prices are zero while base RRP is non-zero"
        in curve.unavailable_reason
    )


@pytest.mark.parametrize(
    ("total_demand", "dispatchable_load", "base_rrp", "reason"),
    [
        (None, 7.75, 20.0, "base requirement component"),
        (8950.0, nan, 20.0, "base requirement component"),
        (8950.0, 7.75, None, "base RRP"),
        (8950.0, 7.75, nan, "base RRP"),
    ],
)
def test_missing_or_non_finite_base_values_fail_without_repair(
    total_demand: float | None,
    dispatchable_load: float | None,
    base_rrp: float | None,
    reason: str,
) -> None:
    curve = construct_native_curve(
        vintage_id=1,
        base=base_record(
            Product.P5,
            total_demand=total_demand,
            dispatchable_load=dispatchable_load,
            base_rrp=base_rrp,
        ),
        sensitivities=sensitivity_rows(Product.P5, {-200.0: 1.0, 200.0: 2.0, 350.0: 3.0}),
        scenario_shocks={"2": -200.0, "1": 200.0, "3": 350.0},
    )

    assert curve.quality_status is CurveQualityStatus.FAILED
    assert curve.unavailable_reason is not None
    assert reason in curve.unavailable_reason
    assert curve.base_requirement_mw is None or curve.base_rrp_per_mwh is None


def test_non_finite_scenario_price_fails_and_is_not_substituted() -> None:
    curve = make_curve(
        Product.P5,
        {-200.0: 12.0, 200.0: nan, 350.0: 55.0},
        total_demand=8950.0,
        dispatchable_load=7.75,
        base_rrp=20.44894,
    )

    assert curve.quality_status is CurveQualityStatus.FAILED
    assert point_at_shock(curve, 200.0) is None
    assert curve.unavailable_reason is not None
    assert "scenario 1 has missing or non-finite RRP" in curve.unavailable_reason


def test_source_available_at_or_after_target_is_retained_but_failed() -> None:
    curve = construct_native_curve(
        vintage_id=1,
        base=base_record(
            Product.P5,
            total_demand=8950.0,
            dispatchable_load=7.75,
            base_rrp=20.44894,
        ),
        sensitivities=sensitivity_rows(
            Product.P5,
            {-200.0: 12.0, 200.0: 31.5, 350.0: 55.0},
            available_at=TARGET,
        ),
        scenario_shocks={"2": -200.0, "1": 200.0, "3": 350.0},
    )

    assert curve.available_at == TARGET
    assert curve.quality_status is CurveQualityStatus.FAILED
    assert curve.unavailable_reason is not None
    assert "availability timestamp is at or after target" in curve.unavailable_reason


def test_mismatched_case_row_fails_exact_alignment_instead_of_timestamp_joining() -> None:
    matched = sensitivity_rows(Product.P5, {-200.0: 12.0, 200.0: 31.5, 350.0: 55.0})
    wrong_case = SensitivityPriceRecord(
        product=Product.P5,
        run_id="OTHER-RUN",
        run_timestamp=RUN,
        target_datetime=TARGET,
        region_id="NSW1",
        intervention=0,
        scenario_id="1",
        mapping_version="JAN-2026",
        scenario_rrp_per_mwh=999.0,
        available_at=AVAILABLE,
        availability_basis=AvailabilityBasis.LASTCHANGED_PROXY,
        source_id=20,
        source_member="sensitivity.csv",
        source_row=999,
        source_column="RRP",
    )

    curve = construct_native_curve(
        vintage_id=1,
        base=base_record(
            Product.P5,
            total_demand=8950.0,
            dispatchable_load=7.75,
            base_rrp=20.44894,
        ),
        sensitivities=(*matched, wrong_case),
        scenario_shocks={"2": -200.0, "1": 200.0, "3": 350.0},
    )

    assert curve.quality_status is CurveQualityStatus.FAILED
    assert curve.unavailable_reason is not None
    assert "1 sensitivity row(s) failed exact product/case alignment" in curve.unavailable_reason
    assert point_at_shock(curve, 200.0).price_per_mwh == pytest.approx(31.5)  # type: ignore[union-attr]


def test_duplicate_native_scenario_is_failed_not_resolved_by_row_order() -> None:
    rows = sensitivity_rows(Product.P5, {-200.0: 12.0, 200.0: 31.5, 350.0: 55.0})
    duplicate = replace(rows[0], scenario_rrp_per_mwh=999.0, source_row=998)

    curve = construct_native_curve(
        vintage_id=1,
        base=base_record(
            Product.P5,
            total_demand=8950.0,
            dispatchable_load=7.75,
            base_rrp=20.44894,
        ),
        sensitivities=(*rows, duplicate),
        scenario_shocks={"2": -200.0, "1": 200.0, "3": 350.0},
    )

    assert curve.quality_status is CurveQualityStatus.FAILED
    assert curve.unavailable_reason is not None
    assert "duplicate scenario/shock mapping for scenario 2" in curve.unavailable_reason
    assert len([point for point in curve.points if point.shock_mw == -200.0]) == 1


def test_expected_shock_sets_are_domain_specific() -> None:
    assert EXPECTED_SHOCKS[Product.P5] == (-200.0, 200.0, 350.0)
    assert EXPECTED_SHOCKS[Product.P30] == (-500.0, -200.0, -100.0, 100.0, 200.0, 500.0, 1000.0)
