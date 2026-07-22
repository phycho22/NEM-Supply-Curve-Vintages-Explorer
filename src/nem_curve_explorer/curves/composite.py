"""Versioned fusion of P5 anchors with P30 relative shape."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from nem_curve_explorer.config import ensure_nem_datetime, is_native_p30_target
from nem_curve_explorer.curves.native import point_at_shock
from nem_curve_explorer.models import (
    CurveQualityStatus,
    DerivedCurve,
    DerivedCurvePoint,
    FusionStatus,
    NativeCurve,
    NativeCurvePoint,
    NativePointReference,
    PointOrigin,
    Product,
)

COMPOSITE_METHOD_VERSION = "p5_anchor_p30_shape_v1"
COMPOSITE_SHOCKS = (-500.0, -200.0, -100.0, 0.0, 100.0, 200.0, 350.0, 500.0, 1000.0)
P5_DIRECT_SHOCKS = frozenset((-200.0, 0.0, 200.0, 350.0))


@dataclass(frozen=True, slots=True)
class CompositeCalculation:
    curve: DerivedCurve
    gap_minus_200: float | None
    gap_plus_200: float | None


def _failure(
    status: FusionStatus,
    reason: str,
    p5: NativeCurve | None,
    p30: NativeCurve | None,
) -> CompositeCalculation:
    return CompositeCalculation(
        curve=DerivedCurve(
            derived_curve_id=None,
            method_version=COMPOSITE_METHOD_VERSION,
            status=status,
            failure_reason=reason,
            source_p5_vintage_id=p5.vintage_id if p5 else None,
            source_p30_vintage_id=p30.vintage_id if p30 else None,
            points=(),
            support_mw=None,
        ),
        gap_minus_200=None,
        gap_plus_200=None,
    )


def _reference(point: NativeCurvePoint, role: str) -> NativePointReference:
    if point.point_id is None:
        raise ValueError(f"Native point {point.source_point_key} has no persistent point ID")
    return NativePointReference(point.point_id, role)


def _unique_references(
    entries: tuple[tuple[NativeCurvePoint, str], ...],
) -> tuple[NativePointReference, ...]:
    seen: set[tuple[int, str]] = set()
    result: list[NativePointReference] = []
    for point, role in entries:
        if point.point_id is None:
            raise ValueError(f"Native point {point.source_point_key} has no persistent point ID")
        key = (point.point_id, role)
        if key not in seen:
            seen.add(key)
            result.append(_reference(point, role))
    return tuple(result)


def calculate_composite(
    p5: NativeCurve | None,
    p30: NativeCurve | None,
    *,
    target_datetime: datetime,
    as_of_datetime: datetime,
) -> CompositeCalculation:
    """Apply the exact uncalibrated P5-anchor/P30-shape method."""
    target = ensure_nem_datetime(target_datetime, name="target")
    as_of = ensure_nem_datetime(as_of_datetime, name="as-of")
    if not as_of < target:
        return _failure(
            FusionStatus.TIMING_MISMATCH, "as-of must be strictly before target", p5, p30
        )
    if not is_native_p30_target(target):
        return _failure(FusionStatus.NO_NATIVE_P30_TARGET, "no native P30 target", p5, p30)
    if p5 is None:
        return _failure(FusionStatus.P5_NOT_YET_AVAILABLE, "P5 not yet available", p5, p30)
    if p30 is None:
        return _failure(
            FusionStatus.INCOMPLETE_P30_SCENARIO_SET, "no eligible native P30 curve", p5, p30
        )
    if p5.product is not Product.P5 or p30.product is not Product.P30:
        return _failure(
            FusionStatus.CASE_ALIGNMENT_INVALID, "product/case alignment is invalid", p5, p30
        )
    if (
        p5.target_datetime != target
        or p30.target_datetime != target
        or p5.region_id != p30.region_id
        or p5.intervention != 0
        or p30.intervention != 0
    ):
        return _failure(
            FusionStatus.CASE_ALIGNMENT_INVALID,
            "P5 and P30 target, region, or intervention alignment is invalid",
            p5,
            p30,
        )
    if p5.region_id != "NSW1":
        return _failure(
            FusionStatus.CASE_ALIGNMENT_INVALID,
            f"composite method {COMPOSITE_METHOD_VERSION} is defined only for NSW1; "
            f"{p5.region_id} raw curves remain available",
            p5,
            p30,
        )
    if not (p5.available_at < as_of and p30.available_at < as_of):
        return _failure(
            FusionStatus.TIMING_MISMATCH,
            "native source availability must be strictly before the selected as-of",
            p5,
            p30,
        )
    if not (p5.available_at < target and p30.available_at < target):
        return _failure(
            FusionStatus.TIMING_MISMATCH,
            "native source availability must be strictly before target",
            p5,
            p30,
        )
    if p5.quality_status in (CurveQualityStatus.FAILED, CurveQualityStatus.SUSPICIOUS):
        return _failure(
            FusionStatus.SOURCE_QUALITY_FAILED,
            p5.unavailable_reason or "P5 source-quality check failed",
            p5,
            p30,
        )
    if p30.quality_status in (CurveQualityStatus.FAILED, CurveQualityStatus.SUSPICIOUS):
        return _failure(
            FusionStatus.SOURCE_QUALITY_FAILED,
            p30.unavailable_reason or "P30 source-quality check failed",
            p5,
            p30,
        )

    p5_points = {shock: point_at_shock(p5, shock) for shock in P5_DIRECT_SHOCKS}
    missing_p5 = tuple(shock for shock, point in p5_points.items() if point is None)
    if missing_p5:
        return _failure(
            FusionStatus.MISSING_P5_ANCHOR,
            "missing required P5 anchor(s): " + ", ".join(map(str, sorted(missing_p5))),
            p5,
            p30,
        )
    required_p30 = (-500.0, -200.0, -100.0, 0.0, 100.0, 200.0, 500.0, 1000.0)
    p30_points = {shock: point_at_shock(p30, shock) for shock in required_p30}
    missing_p30 = tuple(shock for shock, point in p30_points.items() if point is None)
    if missing_p30:
        return _failure(
            FusionStatus.INCOMPLETE_P30_SCENARIO_SET,
            "missing required P30 scenario(s): " + ", ".join(map(str, sorted(missing_p30))),
            p5,
            p30,
        )
    if p5.vintage_id is None or p30.vintage_id is None:
        return _failure(
            FusionStatus.CASE_ALIGNMENT_INVALID,
            "native vintage IDs are required for reproducible lineage",
            p5,
            p30,
        )
    if p5.base_requirement_mw is None or p5.base_rrp_per_mwh is None:
        return _failure(FusionStatus.SOURCE_QUALITY_FAILED, "P5 base is incomplete", p5, p30)

    p5_complete = {shock: point for shock, point in p5_points.items() if point is not None}
    p30_complete = {shock: point for shock, point in p30_points.items() if point is not None}

    def g5(shock: float) -> float:
        return p5_complete[shock].relative_price_per_mwh

    def g30(shock: float) -> float:
        return p30_complete[shock].relative_price_per_mwh

    gap_minus = g5(-200.0) - g30(-200.0)
    gap_plus = g5(200.0) - g30(200.0)
    p5_base = p5_complete[0.0]
    p30_base = p30_complete[0.0]
    output: list[DerivedCurvePoint] = []

    for ordinal, shock in enumerate(COMPOSITE_SHOCKS):
        if shock in P5_DIRECT_SHOCKS:
            point = p5_complete[shock]
            relative = point.relative_price_per_mwh
            refs = (_reference(point, "P5_DIRECT"),)
            origin = PointOrigin.P5_DIRECT
        elif shock == -100.0:
            t = (shock - (-200.0)) / 200.0
            relative = (
                g30(shock) + (1.0 - t) * (g5(-200.0) - g30(-200.0)) + t * (g5(0.0) - g30(0.0))
            )
            refs = _unique_references(
                (
                    (p30_complete[-100.0], "P30_INTERIOR_POINT"),
                    (p30_base, "P30_BASE"),
                    (p5_complete[-200.0], "P5_LEFT_ANCHOR"),
                    (p5_base, "P5_BASE"),
                    (p30_complete[-200.0], "P30_LEFT_COMMON_SHOCK"),
                )
            )
            origin = PointOrigin.P30_DERIVED_ON_P5_BASE
        elif shock == 100.0:
            t = shock / 200.0
            relative = g30(shock) + (1.0 - t) * (g5(0.0) - g30(0.0)) + t * (g5(200.0) - g30(200.0))
            refs = _unique_references(
                (
                    (p30_complete[100.0], "P30_INTERIOR_POINT"),
                    (p30_base, "P30_BASE"),
                    (p5_base, "P5_LEFT_ANCHOR"),
                    (p5_complete[200.0], "P5_RIGHT_ANCHOR"),
                    (p30_complete[200.0], "P30_RIGHT_COMMON_SHOCK"),
                )
            )
            origin = PointOrigin.P30_DERIVED_ON_P5_BASE
        elif shock < -200.0:
            relative = g5(-200.0) + g30(shock) - g30(-200.0)
            refs = _unique_references(
                (
                    (p5_complete[-200.0], "P5_NEGATIVE_TAIL_ANCHOR"),
                    (p5_base, "P5_BASE"),
                    (p30_complete[shock], "P30_TAIL_POINT"),
                    (p30_base, "P30_BASE"),
                    (p30_complete[-200.0], "P30_NEGATIVE_TAIL_ANCHOR"),
                )
            )
            origin = PointOrigin.P30_DERIVED_ON_P5_BASE
        else:
            g30_at_350 = g30(200.0) + 0.5 * (g30(500.0) - g30(200.0))
            relative = g5(350.0) + g30(shock) - g30_at_350
            refs = _unique_references(
                (
                    (p5_complete[350.0], "P5_POSITIVE_TAIL_ANCHOR"),
                    (p5_base, "P5_BASE"),
                    (p30_complete[shock], "P30_TAIL_POINT"),
                    (p30_base, "P30_BASE"),
                    (p30_complete[200.0], "P30_INTERPOLATION_LEFT"),
                    (p30_complete[500.0], "P30_INTERPOLATION_RIGHT"),
                )
            )
            origin = PointOrigin.P30_DERIVED_ON_P5_BASE
        output.append(
            DerivedCurvePoint(
                point_id=None,
                ordinal=ordinal,
                shock_mw=shock,
                absolute_requirement_mw=p5.base_requirement_mw + shock,
                absolute_price_per_mwh=p5.base_rrp_per_mwh + relative,
                relative_price_per_mwh=relative,
                origin=origin,
                source_p5_vintage_id=p5.vintage_id,
                source_p30_vintage_id=p30.vintage_id,
                source_points=refs,
                method_version=COMPOSITE_METHOD_VERSION,
            )
        )
    return CompositeCalculation(
        curve=DerivedCurve(
            derived_curve_id=None,
            method_version=COMPOSITE_METHOD_VERSION,
            status=FusionStatus.COMPOSITE_AVAILABLE_UNCALIBRATED,
            failure_reason=None,
            source_p5_vintage_id=p5.vintage_id,
            source_p30_vintage_id=p30.vintage_id,
            points=tuple(output),
            support_mw=(COMPOSITE_SHOCKS[0], COMPOSITE_SHOCKS[-1]),
        ),
        gap_minus_200=gap_minus,
        gap_plus_200=gap_plus,
    )
