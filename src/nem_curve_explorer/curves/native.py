"""Independent construction of native P5 and P30 observed curves."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from math import isclose, isfinite

from nem_curve_explorer.config import ensure_nem_datetime
from nem_curve_explorer.models import (
    AvailabilityBasis,
    CurveQualityStatus,
    NativeCurve,
    NativeCurvePoint,
    PointOrigin,
    Product,
)

EXPECTED_SHOCKS: dict[Product, tuple[float, ...]] = {
    Product.P5: (-200.0, 200.0, 350.0),
    Product.P30: (-500.0, -200.0, -100.0, 100.0, 200.0, 500.0, 1000.0),
}
EXPECTED_SCENARIO_COUNTS: dict[Product, int] = {Product.P5: 3, Product.P30: 7}


@dataclass(frozen=True, slots=True)
class BaseRegionalRecord:
    product: Product
    run_id: str
    run_timestamp: datetime
    target_datetime: datetime
    region_id: str
    intervention: int
    total_demand_mw: float | None
    dispatchable_load_mw: float | None
    base_rrp_per_mwh: float | None
    source_id: int | None
    source_member: str
    source_row: int
    rrp_source_id: int | None = None
    rrp_source_member: str | None = None
    rrp_source_row: int | None = None
    native_point_id: int | None = None


@dataclass(frozen=True, slots=True)
class SensitivityPriceRecord:
    product: Product
    run_id: str
    run_timestamp: datetime
    target_datetime: datetime
    region_id: str
    intervention: int
    scenario_id: str
    mapping_version: str
    scenario_rrp_per_mwh: float | None
    available_at: datetime
    availability_basis: AvailabilityBasis
    source_id: int | None
    source_member: str
    source_row: int
    source_column: str
    native_point_id: int | None = None


def _valid_number(value: float | None) -> bool:
    return value is not None and isfinite(value)


def _matches_base(base: BaseRegionalRecord, row: SensitivityPriceRecord) -> bool:
    return (
        row.product is base.product
        and row.run_id == base.run_id
        and ensure_nem_datetime(row.run_timestamp) == ensure_nem_datetime(base.run_timestamp)
        and ensure_nem_datetime(row.target_datetime) == ensure_nem_datetime(base.target_datetime)
        and row.region_id == base.region_id
        and row.intervention == base.intervention
    )


def construct_native_curve(
    *,
    vintage_id: int | None,
    base: BaseRegionalRecord,
    sensitivities: tuple[SensitivityPriceRecord, ...],
    scenario_shocks: dict[str, float],
) -> NativeCurve:
    """Construct one native curve without smoothing, repair, or extrapolation."""
    target = ensure_nem_datetime(base.target_datetime, name="native target")
    run_timestamp = ensure_nem_datetime(base.run_timestamp, name="native run timestamp")
    matched = tuple(row for row in sensitivities if _matches_base(base, row))
    mismatched = len(sensitivities) - len(matched)
    messages: list[str] = []
    failed = False
    if mismatched:
        messages.append(f"{mismatched} sensitivity row(s) failed exact product/case alignment")
        failed = True

    if not _valid_number(base.total_demand_mw) or not _valid_number(base.dispatchable_load_mw):
        base_requirement = None
        messages.append("missing or non-finite base requirement component")
        failed = True
    else:
        base_requirement = float(base.total_demand_mw) + float(base.dispatchable_load_mw)
    if not _valid_number(base.base_rrp_per_mwh):
        base_rrp = None
        messages.append("missing or non-finite base RRP")
        failed = True
    else:
        base_rrp = float(base.base_rrp_per_mwh)

    seen_scenarios: set[str] = set()
    seen_shocks: set[float] = set()
    scenario_points: list[NativeCurvePoint] = []
    available_values: list[datetime] = []
    availability_bases: set[AvailabilityBasis] = set()
    for row in matched:
        if row.scenario_id not in scenario_shocks:
            continue
        shock = float(scenario_shocks[row.scenario_id])
        if row.scenario_id in seen_scenarios or shock in seen_shocks:
            messages.append(f"duplicate scenario/shock mapping for scenario {row.scenario_id}")
            failed = True
            continue
        seen_scenarios.add(row.scenario_id)
        seen_shocks.add(shock)
        available_values.append(ensure_nem_datetime(row.available_at))
        availability_bases.add(row.availability_basis)
        if not _valid_number(row.scenario_rrp_per_mwh):
            messages.append(f"scenario {row.scenario_id} has missing or non-finite RRP")
            failed = True
            continue
        if base_requirement is None or base_rrp is None:
            continue
        price = float(row.scenario_rrp_per_mwh)
        scenario_points.append(
            NativeCurvePoint(
                point_id=row.native_point_id,
                vintage_id=vintage_id,
                scenario_id=row.scenario_id,
                shock_mw=shock,
                absolute_requirement_mw=base_requirement + shock,
                price_per_mwh=price,
                relative_price_per_mwh=price - base_rrp,
                is_base=False,
                origin=(
                    PointOrigin.P5_DIRECT if base.product is Product.P5 else PointOrigin.P30_DIRECT
                ),
                quality_status=CurveQualityStatus.VALID,
                source_id=row.source_id,
                source_member=row.source_member,
                source_row=row.source_row,
                source_column=row.source_column,
                source_point_key=(
                    f"{base.product}:{base.run_id}:{target.isoformat()}:"
                    f"{base.region_id}:{base.intervention}:{row.scenario_id}"
                ),
            )
        )

    # Shock magnitudes differ by NEM region. The effective source mapping is
    # authoritative for this vintage; product-wide fixed magnitudes would
    # incorrectly reject valid non-NSW native curves.
    expected = {float(shock) for shock in scenario_shocks.values()}
    missing = sorted(expected - seen_shocks)
    if missing:
        messages.append("incomplete scenario set; missing shocks: " + ", ".join(map(str, missing)))
    incomplete = bool(missing)

    suspicious_zero_prices = (
        base.product is Product.P5
        and base_rrp is not None
        and not isclose(base_rrp, 0.0, abs_tol=1e-12)
        and len(scenario_points) == EXPECTED_SCENARIO_COUNTS[Product.P5]
        and all(isclose(point.price_per_mwh, 0.0, abs_tol=1e-12) for point in scenario_points)
    )
    if suspicious_zero_prices:
        messages.append("all three P5 scenario prices are zero while base RRP is non-zero")

    if len(availability_bases) > 1:
        messages.append("sensitivity rows have conflicting availability timestamp bases")
        failed = True
    if not available_values:
        messages.append("no mapped sensitivity availability timestamp")
        failed = True
        available_at = run_timestamp
        availability_basis = AvailabilityBasis.LASTCHANGED_PROXY
    else:
        available_at = max(available_values)
        availability_basis = next(iter(availability_bases))
        if len(set(available_values)) > 1:
            messages.append(
                "scenario rows have differing availability timestamps; latest retained value used"
            )
    if available_at >= target:
        messages.append("source availability timestamp is at or after target")
        failed = True

    points: list[NativeCurvePoint] = []
    if base_requirement is not None and base_rrp is not None:
        points.append(
            NativeCurvePoint(
                point_id=base.native_point_id,
                vintage_id=vintage_id,
                scenario_id=None,
                shock_mw=0.0,
                absolute_requirement_mw=base_requirement,
                price_per_mwh=base_rrp,
                relative_price_per_mwh=0.0,
                is_base=True,
                origin=(
                    PointOrigin.P5_DIRECT if base.product is Product.P5 else PointOrigin.P30_DIRECT
                ),
                quality_status=CurveQualityStatus.VALID,
                source_id=base.rrp_source_id or base.source_id,
                source_member=base.rrp_source_member or base.source_member,
                source_row=base.rrp_source_row or base.source_row,
                source_column="RRP",
                source_point_key=(
                    f"{base.product}:{base.run_id}:{target.isoformat()}:"
                    f"{base.region_id}:{base.intervention}:BASE"
                ),
            )
        )
    points.extend(scenario_points)
    points.sort(key=lambda point: point.shock_mw)

    if failed:
        quality = CurveQualityStatus.FAILED
    elif suspicious_zero_prices:
        quality = CurveQualityStatus.SUSPICIOUS
    elif incomplete:
        quality = CurveQualityStatus.INCOMPLETE
    else:
        quality = CurveQualityStatus.VALID
    timing_warning = (
        "P5 availability uses sensitivity LASTCHANGED as a proxy, not an exact publication time"
        if base.product is Product.P5 and availability_basis is AvailabilityBasis.LASTCHANGED_PROXY
        else None
    )
    return NativeCurve(
        vintage_id=vintage_id,
        product=base.product,
        target_datetime=target,
        available_at=available_at,
        availability_basis=availability_basis,
        run_id=base.run_id,
        run_timestamp=run_timestamp,
        region_id=base.region_id,
        intervention=base.intervention,
        base_requirement_mw=base_requirement,
        base_rrp_per_mwh=base_rrp,
        points=tuple(points),
        quality_status=quality,
        unavailable_reason="; ".join(messages) or None,
        base_source_id=base.source_id,
        sensitivity_source_id=matched[0].source_id if matched else None,
        timing_warning=timing_warning,
    )


def point_at_shock(curve: NativeCurve, shock_mw: float) -> NativeCurvePoint | None:
    return next(
        (point for point in curve.points if isclose(point.shock_mw, shock_mw, abs_tol=1e-9)),
        None,
    )
