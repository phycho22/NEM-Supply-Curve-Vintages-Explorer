"""Service tests over the bounded official 2026-01-10 12:30 extraction."""

from __future__ import annotations

from datetime import timedelta
from typing import TYPE_CHECKING

import pytest

from nem_curve_explorer.config import parse_nem_datetime
from nem_curve_explorer.curves.service import CurveService, CurveServiceError
from nem_curve_explorer.models import (
    AvailabilityBasis,
    CurveAvailabilityStatus,
    CurveQualityStatus,
    FusionStatus,
    NativeCurve,
    Product,
)
from nem_curve_explorer.storage.sqlite_store import AsofStateRecord, StorageConflictError

if TYPE_CHECKING:
    from conftest import Checked1230Database, NonHalfHourDatabase


def test_checked_early_state_is_p30_only_with_actual_first_publication(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    as_of = parse_nem_datetime("2026-01-09 12:50:00")
    bundle = context.service.get_curve_bundle(context.target, as_of)

    assert bundle.p5_curve is None
    assert bundle.p5_selection.availability_status is CurveAvailabilityStatus.P5_NOT_YET_AVAILABLE
    assert bundle.p5_selection.unavailable_reason == "P5 not yet available"
    assert bundle.p30_curve is not None
    assert bundle.p30_curve.run_id == "2026010918:RUNNO=1"
    assert bundle.p30_curve.available_at == parse_nem_datetime("2026-01-09 12:47:17")
    assert bundle.p30_curve.availability_basis is AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP
    assert bundle.p30_selection.source_age_seconds == 163
    assert bundle.p5_forecast_reference is None
    assert bundle.p5_forecast_reference_unavailable_reason == "P5 not yet available"
    assert bundle.p30_forecast_reference is not None
    assert bundle.p30_forecast_reference.product is Product.P30
    assert bundle.p30_forecast_reference.delta_mw == 0.0
    assert bundle.composite_curve.status is FusionStatus.P5_NOT_YET_AVAILABLE
    assert bundle.composite_curve.failure_reason == "P5 not yet available"
    assert bundle.composite_curve.points == ()


def test_checked_1135_keeps_suspicious_p5_and_p30_visible_but_fusion_fails(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    bundle = context.service.get_curve_bundle(
        context.target, parse_nem_datetime("2026-01-10 11:35:00")
    )

    assert bundle.p5_curve is not None
    assert bundle.p30_curve is not None
    assert bundle.p5_curve.run_id == "P5:202601101135"
    assert bundle.p5_curve.available_at == parse_nem_datetime("2026-01-10 11:34:09")
    assert bundle.p5_curve.quality_status is CurveQualityStatus.SUSPICIOUS
    assert [point.price_per_mwh for point in bundle.p5_curve.points if not point.is_base] == [
        0.0,
        0.0,
        0.0,
    ]
    expected_reason = "all three P5 scenario prices are zero while base RRP is non-zero"
    assert bundle.p5_curve.unavailable_reason == expected_reason
    assert bundle.p5_selection.availability_status is CurveAvailabilityStatus.AVAILABLE
    assert bundle.p30_selection.availability_status is CurveAvailabilityStatus.AVAILABLE
    assert bundle.p5_forecast_reference is not None
    assert bundle.p5_forecast_reference.quality_status is CurveQualityStatus.SUSPICIOUS
    assert bundle.p5_forecast_reference_unavailable_reason is None
    assert bundle.composite_curve.status is FusionStatus.SOURCE_QUALITY_FAILED
    assert bundle.composite_curve.failure_reason == expected_reason
    assert bundle.composite_curve.points == ()
    assert bundle.diagnostics.source_quality_messages == (f"P5: {expected_reason}",)


def test_checked_1140_is_first_usable_p5_anchor_and_composite_is_available(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    bundle = context.service.get_curve_bundle(
        context.target, parse_nem_datetime("2026-01-10 11:40:00")
    )

    assert bundle.p5_curve is not None
    assert bundle.p30_curve is not None
    assert bundle.p5_curve.run_id == "P5:202601101140"
    assert bundle.p5_curve.available_at == parse_nem_datetime("2026-01-10 11:38:39")
    assert bundle.p30_curve.run_id == "2026011016:RUNNO=1"
    assert bundle.p30_curve.available_at == parse_nem_datetime("2026-01-10 11:38:26")
    assert bundle.p5_curve.quality_status is CurveQualityStatus.VALID
    assert bundle.p30_curve.quality_status is CurveQualityStatus.VALID
    assert bundle.composite_curve.status is FusionStatus.COMPOSITE_AVAILABLE_UNCALIBRATED
    assert len(bundle.composite_curve.points) == 9
    assert bundle.composite_curve.source_p5_vintage_id == bundle.p5_curve.vintage_id
    assert bundle.composite_curve.source_p30_vintage_id == bundle.p30_curve.vintage_id


def test_final_checked_state_has_exact_bases_gaps_times_ages_and_proxy_warning(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    as_of = parse_nem_datetime("2026-01-10 12:29:59")
    bundle = context.service.get_curve_bundle(context.target, as_of)

    assert bundle.p5_curve is not None
    assert bundle.p30_curve is not None
    assert bundle.p5_curve.base_requirement_mw == pytest.approx(8957.75, abs=1e-9)
    assert bundle.p5_curve.base_rrp_per_mwh == pytest.approx(20.44894, abs=1e-9)
    assert bundle.p30_curve.base_requirement_mw == pytest.approx(8924.35, abs=1e-9)
    assert bundle.p30_curve.base_rrp_per_mwh == pytest.approx(12.18288, abs=1e-9)
    p5_base = next(point for point in bundle.p5_curve.points if point.is_base)
    p30_base = next(point for point in bundle.p30_curve.points if point.is_base)
    assert bundle.p5_forecast_reference is not None
    assert bundle.p30_forecast_reference is not None
    assert bundle.p5_forecast_reference.requirement_mw == pytest.approx(8957.75, abs=1e-9)
    assert bundle.p5_forecast_reference.price_per_mwh == pytest.approx(20.44894, abs=1e-9)
    assert bundle.p5_forecast_reference.delta_mw == 0.0
    assert bundle.p5_forecast_reference.native_curve_point_id == p5_base.point_id
    assert bundle.p5_forecast_reference.source_vintage_id == bundle.p5_curve.vintage_id
    assert bundle.p5_forecast_reference.source_available_at == bundle.p5_curve.available_at
    assert bundle.p5_forecast_reference.availability_basis is AvailabilityBasis.LASTCHANGED_PROXY
    assert bundle.p5_forecast_reference.run_or_case_id == bundle.p5_curve.run_id
    assert bundle.p30_forecast_reference.requirement_mw == pytest.approx(8924.35, abs=1e-9)
    assert bundle.p30_forecast_reference.price_per_mwh == pytest.approx(12.18288, abs=1e-9)
    assert bundle.p30_forecast_reference.delta_mw == 0.0
    assert bundle.p30_forecast_reference.native_curve_point_id == p30_base.point_id
    assert bundle.p30_forecast_reference.source_vintage_id == bundle.p30_curve.vintage_id
    assert bundle.p30_forecast_reference.source_available_at == bundle.p30_curve.available_at
    assert (
        bundle.p30_forecast_reference.availability_basis
        is AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP
    )
    assert bundle.p30_forecast_reference.run_or_case_id == bundle.p30_curve.run_id
    assert not hasattr(bundle, "composite_forecast_reference")
    assert bundle.p5_selection.available_at == parse_nem_datetime("2026-01-10 12:27:42")
    assert bundle.p5_selection.availability_basis is AvailabilityBasis.LASTCHANGED_PROXY
    assert bundle.p5_selection.source_age_seconds == 137
    assert bundle.p30_selection.available_at == parse_nem_datetime("2026-01-10 12:08:25")
    assert bundle.p30_selection.availability_basis is AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP
    assert bundle.p30_selection.source_age_seconds == 1294
    assert bundle.minutes_to_target == pytest.approx(1.0 / 60.0)
    assert bundle.diagnostics.p5_p30_gap_minus_200 == pytest.approx(-4.03268, abs=1e-6)
    assert bundle.diagnostics.p5_p30_gap_plus_200 == pytest.approx(10.98792, abs=1e-6)
    assert bundle.diagnostics.p5_complete
    assert bundle.diagnostics.p30_complete
    assert bundle.diagnostics.timing_warnings == (
        "P5 availability uses sensitivity LASTCHANGED as a proxy, not an exact publication time",
    )


def test_later_states_refresh_only_the_newly_eligible_native_product(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    at_1140 = context.service.get_curve_bundle(
        context.target, parse_nem_datetime("2026-01-10 11:40:00")
    )
    at_1145 = context.service.get_curve_bundle(
        context.target, parse_nem_datetime("2026-01-10 11:45:00")
    )
    assert at_1140.p5_selection.vintage_id != at_1145.p5_selection.vintage_id
    assert at_1140.p30_selection.vintage_id == at_1145.p30_selection.vintage_id
    assert at_1140.p30_selection.available_at == at_1145.p30_selection.available_at
    assert at_1145.p30_selection.source_age_seconds == (
        at_1140.p30_selection.source_age_seconds + 5 * 60
    )

    at_1205 = context.service.get_curve_bundle(
        context.target, parse_nem_datetime("2026-01-10 12:05:00")
    )
    at_1210 = context.service.get_curve_bundle(
        context.target, parse_nem_datetime("2026-01-10 12:10:00")
    )
    assert at_1205.p5_selection.vintage_id != at_1210.p5_selection.vintage_id
    assert at_1205.p30_selection.vintage_id != at_1210.p30_selection.vintage_id
    assert at_1205.p30_selection.available_at == parse_nem_datetime("2026-01-10 11:38:26")
    assert at_1210.p30_selection.available_at == parse_nem_datetime("2026-01-10 12:08:25")


def test_exact_state_and_strict_source_boundaries_prevent_later_information_leakage(
    checked_1230_database: Checked1230Database,
) -> None:
    context = checked_1230_database
    first_p5_available = parse_nem_datetime("2026-01-10 11:34:09")
    assert (
        context.store.select_latest_eligible_vintage(
            product=Product.P5,
            target_datetime=context.target,
            as_of_datetime=first_p5_available,
        )
        is None
    )
    assert (
        context.store.select_latest_eligible_vintage(
            product=Product.P5,
            target_datetime=context.target,
            as_of_datetime=first_p5_available + timedelta(seconds=1),
        )
        == context.p5_vintage_ids[0]
    )

    with pytest.raises(CurveServiceError, match="No exact as-of state"):
        context.service.get_curve_bundle(context.target, parse_nem_datetime("2026-01-10 11:41:00"))
    with pytest.raises(CurveServiceError, match="strictly before"):
        context.service.get_curve_bundle(context.target, context.target)
    with pytest.raises(StorageConflictError, match="available_at < as_of"):
        context.store.upsert_asof_state(
            target_datetime=context.target,
            as_of_datetime=first_p5_available,
            latest_p5_vintage_id=context.p5_vintage_ids[0],
            latest_p30_vintage_id=None,
        )

    at_1140 = context.service.get_curve_bundle(
        context.target, parse_nem_datetime("2026-01-10 11:40:00")
    )
    assert at_1140.p5_curve is not None
    assert at_1140.p5_curve.run_id == "P5:202601101140"
    assert at_1140.p5_curve.available_at < at_1140.as_of_datetime < context.target
    assert all(
        context.store.load_native_curve(vintage_id).available_at >= at_1140.as_of_datetime
        for vintage_id in context.p5_vintage_ids[2:]
    )


def test_1235_is_p5_only_and_never_attaches_adjacent_p30(
    non_half_hour_database: NonHalfHourDatabase,
) -> None:
    context = non_half_hour_database
    bundle = context.service.get_curve_bundle(context.target, context.as_of)

    assert not bundle.target_p30_compatible
    assert bundle.p5_curve is not None
    assert bundle.p30_curve is None
    assert bundle.p30_selection.availability_status is CurveAvailabilityStatus.NO_NATIVE_P30_TARGET
    assert bundle.p30_selection.unavailable_reason == "no native P30 target"
    assert bundle.composite_curve.status is FusionStatus.NO_NATIVE_P30_TARGET
    assert bundle.composite_curve.failure_reason == "no native P30 target"
    assert bundle.composite_curve.points == ()
    assert bundle.p5_forecast_reference is not None
    assert bundle.p30_forecast_reference is None
    assert bundle.p30_forecast_reference_unavailable_reason == "no native P30 target"
    assert context.store.table_counts()["curve_vintage"] == 1


@pytest.mark.parametrize(
    ("base_requirement", "base_rrp", "expected_reason"),
    (
        (None, 10.0, "missing base requirement"),
        (float("nan"), 10.0, "invalid base requirement"),
        (100.0, None, "missing base RRP"),
        (100.0, float("nan"), "invalid base RRP"),
    ),
)
def test_missing_or_nonfinite_native_base_has_explicit_forecast_reference_reason(
    base_requirement: float | None,
    base_rrp: float | None,
    expected_reason: str,
) -> None:
    target = parse_nem_datetime("2026-01-10 12:35:00")
    as_of = parse_nem_datetime("2026-01-10 12:30:00")
    available_at = parse_nem_datetime("2026-01-10 12:29:00")
    curve = NativeCurve(
        vintage_id=1,
        product=Product.P5,
        target_datetime=target,
        available_at=available_at,
        availability_basis=AvailabilityBasis.LASTCHANGED_PROXY,
        run_id="P5:INVALID_BASE",
        run_timestamp=available_at,
        region_id="NSW1",
        intervention=0,
        base_requirement_mw=base_requirement,
        base_rrp_per_mwh=base_rrp,
        points=(),
        quality_status=CurveQualityStatus.FAILED,
        unavailable_reason=None,
        base_source_id=None,
        sensitivity_source_id=None,
    )
    state = AsofStateRecord(
        asof_state_id=1,
        region_id="NSW1",
        target_datetime=target,
        as_of_datetime=as_of,
        latest_p5_vintage_id=1,
        latest_p30_vintage_id=None,
        native_target_compatible=False,
        availability_status=CurveAvailabilityStatus.AVAILABLE,
    )

    class BaseFailureStore:
        def get_asof_state(self, *args: object, **kwargs: object) -> AsofStateRecord:
            return state

        def load_native_curve(self, vintage_id: int) -> NativeCurve:
            assert vintage_id == 1
            return curve

        def load_derived_curve(self, *args: object, **kwargs: object) -> None:
            return None

        def derived_gaps(self, *args: object, **kwargs: object) -> None:
            return None

    bundle = CurveService(BaseFailureStore()).get_curve_bundle(target, as_of)  # type: ignore[arg-type]
    assert bundle.p5_forecast_reference is None
    assert bundle.p5_forecast_reference_unavailable_reason == expected_reason
