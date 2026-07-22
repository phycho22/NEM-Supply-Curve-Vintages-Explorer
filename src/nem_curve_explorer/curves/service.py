"""Read-only application service for one exact target and as-of state."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, datetime
from math import isclose, isfinite
from typing import Final

from nem_curve_explorer.config import (
    delivery_targets,
    ensure_nem_datetime,
    is_native_p30_target,
)
from nem_curve_explorer.curves.composite import (
    COMPOSITE_METHOD_VERSION,
    CompositeCalculation,
    calculate_composite,
)
from nem_curve_explorer.curves.native import EXPECTED_SCENARIO_COUNTS
from nem_curve_explorer.models import (
    AxisBounds,
    CurveAvailabilityStatus,
    CurveBundle,
    CurveDiagnostics,
    CurveQualityStatus,
    DerivedCurve,
    ForecastReference,
    FusionStatus,
    NativeCurve,
    Product,
    SourceSelection,
    TargetPlotEnvelope,
)
from nem_curve_explorer.storage.sqlite_store import SQLiteStore

AXIS_PADDING_FRACTION: Final = 0.05
REQUIREMENT_FALLBACK_SPAN_MW: Final = 10.0
PRICE_FALLBACK_SPAN_PER_MWH: Final = 1.0
TARGET_PLOT_ENVELOPE_SCOPE: Final = "exact_target_referenced_asof_history"


class CurveServiceError(ValueError):
    """Raised when an exact persisted browsing state is unavailable."""


@dataclass(frozen=True, slots=True)
class TargetCapability:
    target_datetime: datetime
    label: str
    detail: str


def padded_axis_bounds(
    points: Iterable[tuple[float, float]],
    *,
    x_fallback_span: float,
    y_fallback_span: float,
    include_zero: bool = False,
) -> AxisBounds:
    """Return finite extrema with five-percent or deterministic zero-span padding."""
    if not isfinite(x_fallback_span) or x_fallback_span <= 0:
        raise ValueError("x fallback span must be finite and positive")
    if not isfinite(y_fallback_span) or y_fallback_span <= 0:
        raise ValueError("y fallback span must be finite and positive")
    finite_points = [
        (float(x_value), float(y_value))
        for x_value, y_value in points
        if isfinite(x_value) and isfinite(y_value)
    ]
    if include_zero:
        finite_points.append((0.0, 0.0))
    if not finite_points:
        finite_points.append((0.0, 0.0))

    x_values = tuple(point[0] for point in finite_points)
    y_values = tuple(point[1] for point in finite_points)

    def padded_limits(values: tuple[float, ...], fallback_span: float) -> tuple[float, float]:
        lower = min(values)
        upper = max(values)
        span = upper - lower
        if span == 0.0:
            half_span = fallback_span / 2.0
            return lower - half_span, upper + half_span
        padding = span * AXIS_PADDING_FRACTION
        return lower - padding, upper + padding

    x_min, x_max = padded_limits(x_values, x_fallback_span)
    y_min, y_max = padded_limits(y_values, y_fallback_span)
    return AxisBounds(x_min=x_min, x_max=x_max, y_min=y_min, y_max=y_max)


def _selection(
    product: Product,
    curve: NativeCurve | None,
    *,
    as_of: datetime,
    unavailable_status: CurveAvailabilityStatus,
    unavailable_reason: str,
) -> SourceSelection:
    if curve is None:
        return SourceSelection(
            product=product,
            availability_status=unavailable_status,
            vintage_id=None,
            available_at=None,
            availability_basis=None,
            run_id=None,
            source_age_seconds=None,
            unavailable_reason=unavailable_reason,
        )
    return SourceSelection(
        product=product,
        availability_status=CurveAvailabilityStatus.AVAILABLE,
        vintage_id=curve.vintage_id,
        available_at=curve.available_at,
        availability_basis=curve.availability_basis,
        run_id=curve.run_id,
        source_age_seconds=int((as_of - curve.available_at).total_seconds()),
        unavailable_reason=None,
    )


def _strictly_eligible(curve: NativeCurve | None, as_of: datetime, target: datetime) -> bool:
    return curve is not None and curve.available_at < as_of and curve.available_at < target


def _is_complete(curve: NativeCurve | None) -> bool:
    if curve is None:
        return False
    shocks = {point.shock_mw for point in curve.points}
    return (
        0.0 in shocks
        and len(shocks) == EXPECTED_SCENARIO_COUNTS[curve.product] + 1
        and len(curve.points) == len(shocks)
    )


def _forecast_reference(
    curve: NativeCurve | None,
    *,
    unavailable_reason: str | None,
) -> tuple[ForecastReference | None, str | None]:
    """Expose a native zero-shock point without inferring values from chart arrays."""
    if curve is None:
        return None, unavailable_reason or "native curve unavailable"
    if curve.base_requirement_mw is None:
        return None, curve.unavailable_reason or "missing base requirement"
    if not isfinite(curve.base_requirement_mw):
        return None, curve.unavailable_reason or "invalid base requirement"
    if curve.base_rrp_per_mwh is None:
        return None, curve.unavailable_reason or "missing base RRP"
    if not isfinite(curve.base_rrp_per_mwh):
        return None, curve.unavailable_reason or "invalid base RRP"
    base_points = tuple(
        point
        for point in curve.points
        if point.is_base and isclose(point.shock_mw, 0.0, abs_tol=1e-12)
    )
    if len(base_points) != 1:
        return None, curve.unavailable_reason or "missing unique native zero-shock base point"
    point = base_points[0]
    if not all(
        isfinite(value)
        for value in (
            point.absolute_requirement_mw,
            point.price_per_mwh,
            point.relative_price_per_mwh,
        )
    ):
        return None, curve.unavailable_reason or "invalid native base point"
    if point.quality_status is CurveQualityStatus.FAILED:
        return None, curve.unavailable_reason or "native base point quality failed"
    if not (
        isclose(point.absolute_requirement_mw, curve.base_requirement_mw, abs_tol=1e-9)
        and isclose(point.price_per_mwh, curve.base_rrp_per_mwh, abs_tol=1e-9)
        and isclose(point.relative_price_per_mwh, 0.0, abs_tol=1e-12)
    ):
        return None, "native zero-shock point does not match the curve base"
    if curve.vintage_id is None:
        return None, "native base has no stored vintage ID"
    if point.point_id is None:
        return None, "native base has no stored point ID"
    return (
        ForecastReference(
            product=curve.product,
            requirement_mw=point.absolute_requirement_mw,
            price_per_mwh=point.price_per_mwh,
            delta_mw=0.0,
            native_curve_point_id=point.point_id,
            source_vintage_id=curve.vintage_id,
            source_available_at=curve.available_at,
            availability_basis=curve.availability_basis,
            run_or_case_id=curve.run_id,
            quality_status=curve.quality_status,
        ),
        None,
    )


class CurveService:
    """The sole curve-state boundary used by both CLI and Tkinter."""

    def __init__(
        self,
        store: SQLiteStore,
        *,
        region_id: str = "NSW1",
        method_version: str = COMPOSITE_METHOD_VERSION,
    ) -> None:
        self._store = store
        self.region_id = region_id
        self.method_version = method_version

    def available_delivery_days(self) -> tuple[date, ...]:
        return self._store.available_delivery_days(region_id=self.region_id)

    def as_of_states(self, target_datetime: datetime) -> tuple[datetime, ...]:
        target = ensure_nem_datetime(target_datetime, name="target")
        return tuple(
            row.as_of_datetime
            for row in self._store.asof_states_for_target(target, region_id=self.region_id)
        )

    def get_target_plot_envelope(self, target_datetime: datetime) -> TargetPlotEnvelope:
        """Return display-only bounds over stored history for one exact target."""
        target = ensure_nem_datetime(target_datetime, name="target")
        history = self._store.load_target_plot_history(
            target,
            method_version=self.method_version,
            region_id=self.region_id,
        )
        all_points = (*history.native_points, *history.derived_points)
        absolute_bounds = padded_axis_bounds(
            ((point.absolute_requirement_mw, point.absolute_price_per_mwh) for point in all_points),
            x_fallback_span=REQUIREMENT_FALLBACK_SPAN_MW,
            y_fallback_span=PRICE_FALLBACK_SPAN_PER_MWH,
        )
        relative_bounds = padded_axis_bounds(
            ((point.shock_mw, point.relative_price_per_mwh) for point in all_points),
            x_fallback_span=REQUIREMENT_FALLBACK_SPAN_MW,
            y_fallback_span=PRICE_FALLBACK_SPAN_PER_MWH,
            include_zero=True,
        )
        return TargetPlotEnvelope(
            target_datetime=target,
            absolute_bounds=absolute_bounds,
            relative_bounds=relative_bounds,
            asof_state_count=history.asof_state_count,
            distinct_p5_vintage_count=len(history.p5_vintage_ids),
            distinct_p30_vintage_count=len(history.p30_vintage_ids),
            successful_composite_count=history.successful_composite_count,
            composite_method_version=self.method_version,
            scope=TARGET_PLOT_ENVELOPE_SCOPE,
        )

    def get_curve_bundle(self, target_datetime: datetime, as_of_datetime: datetime) -> CurveBundle:
        """Return immutable state for an exact persisted target/slider pair."""
        target = ensure_nem_datetime(target_datetime, name="target")
        as_of = ensure_nem_datetime(as_of_datetime, name="as-of")
        if not as_of < target:
            raise CurveServiceError("selected as-of must be strictly before the fixed target")
        state = self._store.get_asof_state(target, as_of, region_id=self.region_id)
        if state is None:
            raise CurveServiceError(
                f"No exact as-of state for target {target.isoformat()} at {as_of.isoformat()}"
            )
        compatible = is_native_p30_target(target)
        if state.native_target_compatible != compatible:
            raise CurveServiceError("Stored target compatibility conflicts with the fixed target")

        loaded_p5 = (
            self._store.load_native_curve(state.latest_p5_vintage_id)
            if state.latest_p5_vintage_id is not None
            else None
        )
        loaded_p30 = (
            self._store.load_native_curve(state.latest_p30_vintage_id)
            if compatible and state.latest_p30_vintage_id is not None
            else None
        )
        p5 = loaded_p5 if _strictly_eligible(loaded_p5, as_of, target) else None
        p30 = loaded_p30 if _strictly_eligible(loaded_p30, as_of, target) else None
        if loaded_p5 is not None and p5 is None:
            p5_status = CurveAvailabilityStatus.TIMING_REJECTED
            p5_reason = "P5 source timestamp is not strictly before as-of and target"
        elif p5 is None:
            p5_status = CurveAvailabilityStatus.P5_NOT_YET_AVAILABLE
            p5_reason = "P5 not yet available"
        else:
            p5_status = CurveAvailabilityStatus.AVAILABLE
            p5_reason = ""
        if not compatible:
            p30_status = CurveAvailabilityStatus.NO_NATIVE_P30_TARGET
            p30_reason = "no native P30 target"
        elif loaded_p30 is not None and p30 is None:
            p30_status = CurveAvailabilityStatus.TIMING_REJECTED
            p30_reason = "P30 source timestamp is not strictly before as-of and target"
        elif p30 is None:
            p30_status = CurveAvailabilityStatus.NO_ELIGIBLE_SOURCE
            p30_reason = "no eligible native P30 curve"
        else:
            p30_status = CurveAvailabilityStatus.AVAILABLE
            p30_reason = ""

        p5_selection = _selection(
            Product.P5,
            p5,
            as_of=as_of,
            unavailable_status=p5_status,
            unavailable_reason=p5_reason,
        )
        p30_selection = _selection(
            Product.P30,
            p30,
            as_of=as_of,
            unavailable_status=p30_status,
            unavailable_reason=p30_reason,
        )
        p5_reference, p5_reference_reason = _forecast_reference(
            p5,
            unavailable_reason=p5_selection.unavailable_reason,
        )
        p30_reference, p30_reference_reason = _forecast_reference(
            p30,
            unavailable_reason=p30_selection.unavailable_reason,
        )
        calculation = self._composite_for_state(state.asof_state_id, p5, p30, target, as_of)
        timing_warnings = tuple(
            warning
            for curve in (p5, p30)
            if curve is not None
            for warning in (curve.timing_warning,)
            if warning
        )
        quality_messages = tuple(
            f"{curve.product}: {curve.unavailable_reason}"
            for curve in (p5, p30)
            if curve is not None
            and curve.quality_status is not CurveQualityStatus.VALID
            and curve.unavailable_reason
        )
        return CurveBundle(
            target_datetime=target,
            as_of_datetime=as_of,
            minutes_to_target=(target - as_of).total_seconds() / 60.0,
            target_p30_compatible=compatible,
            region_id=self.region_id,
            p5_selection=p5_selection,
            p30_selection=p30_selection,
            p5_curve=p5,
            p30_curve=p30,
            composite_curve=calculation.curve,
            diagnostics=CurveDiagnostics(
                p5_p30_gap_minus_200=calculation.gap_minus_200,
                p5_p30_gap_plus_200=calculation.gap_plus_200,
                p5_complete=_is_complete(p5),
                p30_complete=_is_complete(p30),
                timing_warnings=timing_warnings,
                source_quality_messages=quality_messages,
            ),
            p5_forecast_reference=p5_reference,
            p30_forecast_reference=p30_reference,
            p5_forecast_reference_unavailable_reason=p5_reference_reason,
            p30_forecast_reference_unavailable_reason=p30_reference_reason,
        )

    def _composite_for_state(
        self,
        asof_state_id: int,
        p5: NativeCurve | None,
        p30: NativeCurve | None,
        target: datetime,
        as_of: datetime,
    ) -> CompositeCalculation:
        cached = self._store.load_derived_curve(asof_state_id, self.method_version)
        gaps = self._store.derived_gaps(asof_state_id, self.method_version)
        if cached is not None and (
            cached.source_p5_vintage_id == (p5.vintage_id if p5 else None)
            and cached.source_p30_vintage_id == (p30.vintage_id if p30 else None)
        ):
            return CompositeCalculation(
                curve=cached,
                gap_minus_200=gaps[0] if gaps else None,
                gap_plus_200=gaps[1] if gaps else None,
            )
        if self.method_version != COMPOSITE_METHOD_VERSION:
            return CompositeCalculation(
                curve=DerivedCurve(
                    derived_curve_id=None,
                    method_version=self.method_version,
                    status=FusionStatus.CASE_ALIGNMENT_INVALID,
                    failure_reason=f"unsupported composite method version {self.method_version}",
                    source_p5_vintage_id=p5.vintage_id if p5 else None,
                    source_p30_vintage_id=p30.vintage_id if p30 else None,
                    points=(),
                    support_mw=None,
                ),
                gap_minus_200=None,
                gap_plus_200=None,
            )
        return calculate_composite(p5, p30, target_datetime=target, as_of_datetime=as_of)

    def target_capabilities(self, delivery_date: date) -> tuple[TargetCapability, ...]:
        """Describe every target, including targets with no source state."""
        result: list[TargetCapability] = []
        for target in delivery_targets(delivery_date):
            states = self.as_of_states(target)
            if not states:
                result.append(
                    TargetCapability(target, "No available curve", "no eligible source state")
                )
                continue
            bundle = self.get_curve_bundle(target, states[-1])
            if bundle.composite_curve.status is FusionStatus.COMPOSITE_AVAILABLE_UNCALIBRATED:
                label = "P5 + P30 + Composite"
                detail = "available"
            elif bundle.p5_curve is not None and bundle.p30_curve is not None:
                label = "P5 + P30"
                detail = bundle.composite_curve.failure_reason or "composite unavailable"
            elif bundle.p5_curve is not None:
                label = "P5 only"
                detail = bundle.p30_selection.unavailable_reason or "P30 unavailable"
            elif bundle.p30_curve is not None:
                label = "P30 only"
                detail = bundle.p5_selection.unavailable_reason or "P5 unavailable"
            else:
                label = "No available curve"
                detail = "no eligible native source"
            result.append(TargetCapability(target, label, detail))
        return tuple(result)
