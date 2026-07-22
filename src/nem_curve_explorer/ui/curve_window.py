"""Fixed-target curve window and display-only state transformations.

The pure helpers in this module deliberately accept only immutable
``CurveBundle`` values.  They can therefore be tested without a Tk mainloop,
and the window never becomes an alternative source-selection or curve engine.
"""

from __future__ import annotations

import math
import tkinter as tk
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from tkinter import messagebox, ttk
from typing import TYPE_CHECKING, Final, Literal

from nem_curve_explorer.config import ensure_nem_datetime, validate_region_id
from nem_curve_explorer.curves.service import (
    PRICE_FALLBACK_SPAN_PER_MWH,
    REQUIREMENT_FALLBACK_SPAN_MW,
    CurveService,
    padded_axis_bounds,
)
from nem_curve_explorer.models import (
    AxisBounds,
    CurveBundle,
    ForecastReference,
    FusionStatus,
    Product,
    SourceSelection,
    TargetPlotEnvelope,
)

if TYPE_CHECKING:
    from matplotlib.axes import Axes
    from matplotlib.backend_bases import FigureCanvasBase, MouseEvent
    from matplotlib.lines import Line2D

SeriesName = Literal["p5", "p30", "composite"]

ABSOLUTE_X_LABEL: Final = "Forecast NSW regional requirement under scenario (MW)"
ABSOLUTE_Y_LABEL: Final = "Forecast NSW regional price ($/MWh)"
RELATIVE_X_LABEL: Final = "Demand shock from relevant base (MW)"
RELATIVE_Y_LABEL: Final = "Price change from curve's own base RRP ($/MWh)"
FULL_HISTORY_NOTE: Final = (
    "Axes fixed to full target history for comparison. "
    "Axis framing includes later vintages; curve data remain as-of correct."
)


def absolute_axis_labels(region_id: str) -> tuple[str, str]:
    """Return region-specific absolute labels without changing curve coordinates."""
    canonical = validate_region_id(region_id)
    region_name = "NSW" if canonical == "NSW1" else canonical
    return (
        f"Forecast {region_name} regional requirement under scenario (MW)",
        f"Forecast {region_name} regional price ($/MWh)",
    )


class ViewMode(StrEnum):
    """The one chart's two coordinate systems."""

    ABSOLUTE = "Absolute"
    RELATIVE = "Relative diagnostic"


class AxisRangeMode(StrEnum):
    """Display-only choice between stable history and current-state limits."""

    FULL_TARGET_HISTORY = "Full target history"
    CURRENT_STATE = "Current state"


class SeriesKey(StrEnum):
    P5 = "p5"
    P30 = "p30"
    COMPOSITE = "composite"


@dataclass(frozen=True, slots=True)
class SeriesControl:
    """Availability and user visibility for one independently switchable line."""

    enabled: bool
    selected: bool
    unavailable_reason: str | None


@dataclass(frozen=True, slots=True)
class CurveControlState:
    """Pure checkbutton state; it never owns or mutates a curve bundle."""

    p5: SeriesControl
    p30: SeriesControl
    composite: SeriesControl

    def get(self, series: SeriesName | SeriesKey) -> SeriesControl:
        return getattr(self, str(series))

    def with_selection(self, series: SeriesName | SeriesKey, selected: bool) -> CurveControlState:
        key = str(series)
        current = self.get(key)
        if not current.enabled:
            return self
        return replace(self, **{key: replace(current, selected=bool(selected))})

    def composite_only(self) -> CurveControlState:
        """Change visibility only, retaining all availability and reasons."""
        if not self.composite.enabled:
            return self
        return replace(
            self,
            p5=replace(self.p5, selected=False),
            p30=replace(self.p30, selected=False),
            composite=replace(self.composite, selected=True),
        )


def _next_control(
    enabled: bool,
    reason: str | None,
    previous: SeriesControl | None,
) -> SeriesControl:
    if not enabled:
        return SeriesControl(False, False, reason)
    # Available lines start selected.  A line becoming available at a later
    # slider state also starts selected, while an explicit user choice is
    # retained for a line that stayed available.
    selected = previous is None or not previous.enabled or previous.selected
    return SeriesControl(True, selected, None)


def control_state_for_bundle(
    bundle: CurveBundle,
    previous: CurveControlState | None = None,
) -> CurveControlState:
    """Derive checkbutton availability without performing curve calculations."""
    p5_enabled = bundle.p5_curve is not None
    p30_enabled = bundle.p30_curve is not None
    composite_enabled = (
        bundle.composite_curve.status is FusionStatus.COMPOSITE_AVAILABLE_UNCALIBRATED
        and bool(bundle.composite_curve.points)
    )
    composite_reason = (
        None
        if composite_enabled
        else (bundle.composite_curve.failure_reason or bundle.composite_curve.status.value)
    )
    return CurveControlState(
        p5=_next_control(
            p5_enabled,
            None if p5_enabled else bundle.p5_selection.unavailable_reason,
            previous.p5 if previous else None,
        ),
        p30=_next_control(
            p30_enabled,
            None if p30_enabled else bundle.p30_selection.unavailable_reason,
            previous.p30 if previous else None,
        ),
        composite=_next_control(
            composite_enabled,
            composite_reason,
            previous.composite if previous else None,
        ),
    )


def composite_only_visibility(state: CurveControlState) -> CurveControlState:
    """Public pure helper used by both the button callback and tests."""
    return state.composite_only()


def snap_slider_index(raw_value: float | str, state_count: int) -> int:
    """Round and clamp a continuous Tk scale value to an explicit state index."""
    if state_count <= 0:
        raise ValueError("state_count must be positive")
    try:
        numeric = float(raw_value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"invalid slider value {raw_value!r}") from exc
    if not math.isfinite(numeric):
        raise ValueError("slider value must be finite")
    rounded = math.floor(numeric + 0.5)
    return max(0, min(state_count - 1, rounded))


@dataclass(frozen=True, slots=True)
class FixedTargetTimeline:
    """An immutable fixed target mapped to strictly earlier discrete states."""

    target_datetime: datetime
    as_of_states: tuple[datetime, ...]

    def __post_init__(self) -> None:
        target = ensure_nem_datetime(self.target_datetime, name="fixed target")
        states = tuple(
            ensure_nem_datetime(value, name="as-of state") for value in self.as_of_states
        )
        if states != tuple(sorted(set(states))):
            raise ValueError("as-of states must be unique and strictly increasing")
        if any(state >= target for state in states):
            raise ValueError("every slider state must be strictly before the fixed target")
        object.__setattr__(self, "target_datetime", target)
        object.__setattr__(self, "as_of_states", states)

    @property
    def initial_index(self) -> int | None:
        return len(self.as_of_states) - 1 if self.as_of_states else None

    def state_at(self, raw_index: float | str) -> datetime:
        return self.as_of_states[snap_slider_index(raw_index, len(self.as_of_states))]


@dataclass(frozen=True, slots=True)
class PlotPoint:
    """One already-calculated bundle point in the selected display coordinates."""

    series: SeriesName
    legend_label: str
    x: float
    y: float
    shock_mw: float
    absolute_requirement_mw: float
    absolute_price_per_mwh: float
    origin: str
    source_vintage_ids: tuple[int, ...]
    source_point_ids: tuple[int, ...]
    method_version: str | None


@dataclass(frozen=True, slots=True)
class PlotSeries:
    key: SeriesName
    legend_label: str
    points: tuple[PlotPoint, ...]


@dataclass(frozen=True, slots=True)
class ForecastReferenceVisibility:
    """Pure visibility decision for native base references and relative zero guides."""

    p5: bool
    p30: bool
    relative_zero: bool


@dataclass(frozen=True, slots=True)
class ForecastReferenceArtists:
    """The three persistent artists used to show one native forecast base."""

    demand_line: Line2D
    price_guide: Line2D
    base_marker: Line2D


def forecast_reference_visibility(
    controls: CurveControlState,
    view_mode: ViewMode,
    p5_reference: ForecastReference | None,
    p30_reference: ForecastReference | None,
) -> ForecastReferenceVisibility:
    """Apply the product/reference visibility rules without touching artists."""
    p5_visible = p5_reference is not None and (
        (controls.p5.enabled and controls.p5.selected)
        or (controls.composite.enabled and controls.composite.selected)
    )
    p30_visible = p30_reference is not None and controls.p30.enabled and controls.p30.selected
    mode = ViewMode(view_mode)
    return ForecastReferenceVisibility(
        p5=p5_visible,
        p30=p30_visible,
        relative_zero=mode is ViewMode.RELATIVE
        and any(
            control.enabled and control.selected
            for control in (controls.p5, controls.p30, controls.composite)
        ),
    )


def _forecast_plot_point(reference: ForecastReference) -> PlotPoint:
    is_p5 = reference.product is Product.P5
    return PlotPoint(
        series="p5" if is_p5 else "p30",
        legend_label="P5 observed" if is_p5 else "P30 observed",
        x=reference.requirement_mw,
        y=reference.price_per_mwh,
        shock_mw=reference.delta_mw,
        absolute_requirement_mw=reference.requirement_mw,
        absolute_price_per_mwh=reference.price_per_mwh,
        origin="P5_DIRECT" if is_p5 else "P30_DIRECT",
        source_vintage_ids=(reference.source_vintage_id,),
        source_point_ids=(reference.native_curve_point_id,),
        method_version=None,
    )


def format_forecast_readout(bundle: CurveBundle) -> str:
    """Format separate product bases without implying a third composite forecast."""

    def product_line(
        label: str,
        reference: ForecastReference | None,
        reason: str | None,
    ) -> str:
        if reference is None:
            return f"{label}: {reason or 'forecast base unavailable'}"
        return (
            f"{label}: {reference.price_per_mwh:,.5f} $/MWh at {reference.requirement_mw:,.2f} MW"
        )

    p5 = product_line(
        "P5",
        bundle.p5_forecast_reference,
        bundle.p5_forecast_reference_unavailable_reason,
    )
    p30 = product_line(
        "P30",
        bundle.p30_forecast_reference,
        bundle.p30_forecast_reference_unavailable_reason,
    )
    composite_anchor = (
        "Composite anchor: P5 base forecast"
        if bundle.p5_forecast_reference is not None
        else "Composite anchor: "
        + (bundle.p5_forecast_reference_unavailable_reason or "P5 forecast base unavailable")
    )
    return f"Base forecasts    {p5}    {p30}    {composite_anchor}"


def current_state_axis_bounds(
    series: tuple[PlotSeries, PlotSeries, PlotSeries],
    controls: CurveControlState,
    view_mode: ViewMode,
    p5_reference: ForecastReference | None,
    p30_reference: ForecastReference | None,
) -> AxisBounds:
    """Return padded limits from drawable current-state data, never guide artists."""
    mode = ViewMode(view_mode)
    coordinates = [
        (point.x, point.y)
        for item in series
        if controls.get(item.key).enabled and controls.get(item.key).selected
        for point in item.points
        if math.isfinite(point.x) and math.isfinite(point.y)
    ]
    visibility = forecast_reference_visibility(controls, mode, p5_reference, p30_reference)
    if mode is ViewMode.ABSOLUTE:
        for reference, visible in (
            (p5_reference, visibility.p5),
            (p30_reference, visibility.p30),
        ):
            if reference is not None and visible:
                coordinates.append((reference.requirement_mw, reference.price_per_mwh))
    elif visibility.relative_zero:
        coordinates.append((0.0, 0.0))
    return padded_axis_bounds(
        coordinates,
        x_fallback_span=REQUIREMENT_FALLBACK_SPAN_MW,
        y_fallback_span=PRICE_FALLBACK_SPAN_PER_MWH,
        include_zero=mode is ViewMode.RELATIVE,
    )


def _ids(*values: int | None) -> tuple[int, ...]:
    return tuple(dict.fromkeys(value for value in values if value is not None))


def plot_series_for_bundle(
    bundle: CurveBundle,
    view_mode: ViewMode = ViewMode.ABSOLUTE,
) -> tuple[PlotSeries, PlotSeries, PlotSeries]:
    """Map immutable service coordinates to display points only."""
    mode = ViewMode(view_mode)
    native_specs = (
        ("p5", "P5 observed", bundle.p5_curve),
        ("p30", "P30 observed", bundle.p30_curve),
    )
    native_series: list[PlotSeries] = []
    for key, label, curve in native_specs:
        points: list[PlotPoint] = []
        if curve is not None:
            for point in sorted(curve.points, key=lambda item: item.shock_mw):
                x = point.absolute_requirement_mw if mode is ViewMode.ABSOLUTE else point.shock_mw
                y = (
                    point.price_per_mwh
                    if mode is ViewMode.ABSOLUTE
                    else point.relative_price_per_mwh
                )
                if not (math.isfinite(x) and math.isfinite(y)):
                    continue
                points.append(
                    PlotPoint(
                        series=key,
                        legend_label=label,
                        x=x,
                        y=y,
                        shock_mw=point.shock_mw,
                        absolute_requirement_mw=point.absolute_requirement_mw,
                        absolute_price_per_mwh=point.price_per_mwh,
                        origin=point.origin.value,
                        source_vintage_ids=_ids(curve.vintage_id),
                        source_point_ids=_ids(point.point_id),
                        method_version=None,
                    )
                )
        native_series.append(PlotSeries(key=key, legend_label=label, points=tuple(points)))

    composite_points: list[PlotPoint] = []
    composite = bundle.composite_curve
    for point in sorted(composite.points, key=lambda item: item.ordinal):
        x = point.absolute_requirement_mw if mode is ViewMode.ABSOLUTE else point.shock_mw
        y = (
            point.absolute_price_per_mwh
            if mode is ViewMode.ABSOLUTE
            else point.relative_price_per_mwh
        )
        if not (math.isfinite(x) and math.isfinite(y)):
            continue
        composite_points.append(
            PlotPoint(
                series="composite",
                legend_label="Composite derived",
                x=x,
                y=y,
                shock_mw=point.shock_mw,
                absolute_requirement_mw=point.absolute_requirement_mw,
                absolute_price_per_mwh=point.absolute_price_per_mwh,
                origin=point.origin.value,
                source_vintage_ids=_ids(point.source_p5_vintage_id, point.source_p30_vintage_id),
                source_point_ids=tuple(
                    dict.fromkeys(reference.native_point_id for reference in point.source_points)
                ),
                method_version=point.method_version,
            )
        )
    native_series.append(
        PlotSeries(
            key="composite",
            legend_label="Composite derived",
            points=tuple(composite_points),
        )
    )
    return native_series[0], native_series[1], native_series[2]


def format_nem_timestamp(value: datetime | None) -> str:
    if value is None:
        return "unavailable"
    return ensure_nem_datetime(value).strftime("%Y-%m-%d %H:%M:%S AEST")


def format_source_selection(product: str, bundle_selection: SourceSelection) -> str:
    """Format a SourceSelection without treating a proxy as publication time."""
    available_at = bundle_selection.available_at
    basis = bundle_selection.availability_basis
    run_id = bundle_selection.run_id
    reason = bundle_selection.unavailable_reason
    if available_at is None:
        return f"{product}: {reason or 'unavailable'}"
    basis_text = basis.value if basis is not None else "unknown timestamp basis"
    run_text = f"; run/case {run_id}" if run_id else ""
    return f"{product}: {format_nem_timestamp(available_at)}; {basis_text}{run_text}"


def format_source_age(seconds: int | None) -> str:
    if seconds is None:
        return "unavailable"
    minutes, remainder = divmod(max(0, seconds), 60)
    return f"{minutes} min {remainder} sec"


def format_point_detail(point: PlotPoint) -> str:
    vintage_text = ", ".join(map(str, point.source_vintage_ids)) or "unavailable"
    point_text = ", ".join(map(str, point.source_point_ids)) or "unavailable"
    method = point.method_version or "native observation"
    return (
        f"Series: {point.legend_label}\n"
        f"Origin: {point.origin}; shock: {point.shock_mw:+g} MW\n"
        f"Requirement: {point.absolute_requirement_mw:.10g} MW; "
        f"price: {point.absolute_price_per_mwh:.10g} $/MWh\n"
        f"Source vintage ID(s): {vintage_text}; source point ID(s): {point_text}; "
        f"method: {method}"
    )


def format_bundle_status(bundle: CurveBundle, controls: CurveControlState) -> str:
    messages = [
        f"Composite: {bundle.composite_curve.status.value}"
        + (
            f" — {bundle.composite_curve.failure_reason}"
            if bundle.composite_curve.failure_reason
            else ""
        )
    ]
    if not controls.p5.enabled:
        messages.append(f"P5: {controls.p5.unavailable_reason or 'unavailable'}")
    elif bundle.p5_curve and bundle.p5_curve.unavailable_reason:
        messages.append(f"P5 quality: {bundle.p5_curve.unavailable_reason}")
    if not controls.p30.enabled:
        messages.append(f"P30: {controls.p30.unavailable_reason or 'unavailable'}")
    elif bundle.p30_curve and bundle.p30_curve.unavailable_reason:
        messages.append(f"P30 quality: {bundle.p30_curve.unavailable_reason}")
    messages.extend(bundle.diagnostics.timing_warnings)
    messages.extend(bundle.diagnostics.source_quality_messages)
    gap_minus = bundle.diagnostics.p5_p30_gap_minus_200
    gap_plus = bundle.diagnostics.p5_p30_gap_plus_200
    if gap_minus is not None:
        messages.append(f"P5-P30 common-shock gap at -200 MW: {gap_minus:.10g} $/MWh")
    if gap_plus is not None:
        messages.append(f"P5-P30 common-shock gap at +200 MW: {gap_plus:+.10g} $/MWh")
    return "\n".join(messages)


class CurveChart:
    """One axes whose curve, base-reference, and zero-guide artists are reused."""

    def __init__(
        self,
        axes: Axes,
        canvas: FigureCanvasBase,
        envelope: TargetPlotEnvelope | None = None,
        *,
        region_id: str = "NSW1",
    ) -> None:
        self.axes = axes
        self.canvas = canvas
        self.envelope = envelope
        self.region_id = validate_region_id(region_id)
        self.lines: dict[SeriesName, Line2D] = {
            "p5": axes.plot([], [], marker="o", linestyle="-", label="P5 observed")[0],
            "p30": axes.plot([], [], marker="s", linestyle="--", label="P30 observed")[0],
            "composite": axes.plot([], [], marker="^", linestyle="-.", label="Composite derived")[
                0
            ],
        }
        self.forecast_artists = {
            "p5": self._create_forecast_artists(self.lines["p5"].get_color()),
            "p30": self._create_forecast_artists(self.lines["p30"].get_color()),
        }
        self.relative_zero_vertical = axes.axvline(
            0.0,
            color="0.45",
            linewidth=0.8,
            linestyle="--",
            alpha=0.55,
            label="_nolegend_",
            visible=False,
        )
        self.relative_zero_horizontal = axes.axhline(
            0.0,
            color="0.45",
            linewidth=0.8,
            linestyle=":",
            alpha=0.55,
            label="_nolegend_",
            visible=False,
        )
        self._series: dict[SeriesName, PlotSeries] = {}
        self._reference_points: dict[Literal["p5", "p30"], PlotPoint] = {}
        self._controls: CurveControlState | None = None
        self._view_mode: ViewMode | None = None
        self._axis_range_mode: AxisRangeMode | None = None
        self._p5_reference: ForecastReference | None = None
        self._p30_reference: ForecastReference | None = None
        self._applied_bounds: AxisBounds | None = None
        axes.grid(True)
        # Explicit handles keep the main legend focused on exactly three series.
        axes.legend(handles=tuple(self.lines.values()))
        self._set_axis_labels(ViewMode.ABSOLUTE)

    def _create_forecast_artists(self, color: str) -> ForecastReferenceArtists:
        demand_line = self.axes.axvline(
            0.0,
            color=color,
            linewidth=0.9,
            linestyle="--",
            alpha=0.55,
            label="_nolegend_",
            visible=False,
        )
        price_guide = self.axes.axhline(
            0.0,
            color=color,
            linewidth=0.9,
            linestyle=":",
            alpha=0.55,
            label="_nolegend_",
            visible=False,
        )
        base_marker = self.axes.plot(
            [],
            [],
            color=color,
            marker="D",
            markeredgecolor="black",
            markeredgewidth=0.7,
            markersize=8,
            linestyle="None",
            label="_nolegend_",
            visible=False,
            zorder=5,
        )[0]
        return ForecastReferenceArtists(demand_line, price_guide, base_marker)

    @property
    def line_ids(self) -> tuple[int, int, int]:
        return tuple(id(self.lines[key]) for key in ("p5", "p30", "composite"))

    @property
    def artist_ids(self) -> tuple[int, ...]:
        """Stable identities used to guard against per-slider artist creation."""
        references = tuple(
            id(artist)
            for key in ("p5", "p30")
            for artist in (
                self.forecast_artists[key].demand_line,
                self.forecast_artists[key].price_guide,
                self.forecast_artists[key].base_marker,
            )
        )
        return (
            self.line_ids
            + references
            + (
                id(self.relative_zero_vertical),
                id(self.relative_zero_horizontal),
            )
        )

    def _set_axis_labels(self, view_mode: ViewMode) -> None:
        if view_mode is ViewMode.ABSOLUTE:
            x_label, y_label = absolute_axis_labels(self.region_id)
            self.axes.set_xlabel(x_label)
            self.axes.set_ylabel(y_label)
        else:
            self.axes.set_xlabel(RELATIVE_X_LABEL)
            self.axes.set_ylabel(RELATIVE_Y_LABEL)

    @staticmethod
    def _reference_is_finite(reference: ForecastReference | None) -> bool:
        return (
            reference is not None
            and math.isfinite(reference.requirement_mw)
            and math.isfinite(reference.price_per_mwh)
        )

    def _update_forecast_artists(
        self,
        controls: CurveControlState,
        view_mode: ViewMode,
        p5_reference: ForecastReference | None,
        p30_reference: ForecastReference | None,
    ) -> None:
        visibility = forecast_reference_visibility(controls, view_mode, p5_reference, p30_reference)
        self._reference_points.clear()
        for key, reference, requested_visible in (
            ("p5", p5_reference, visibility.p5),
            ("p30", p30_reference, visibility.p30),
        ):
            artists = self.forecast_artists[key]
            finite = self._reference_is_finite(reference)
            absolute_visible = view_mode is ViewMode.ABSOLUTE and requested_visible and finite
            if reference is not None and finite:
                artists.demand_line.set_xdata((reference.requirement_mw,) * 2)
                artists.price_guide.set_ydata((reference.price_per_mwh,) * 2)
                artists.base_marker.set_data(
                    (reference.requirement_mw,), (reference.price_per_mwh,)
                )
                if absolute_visible:
                    self._reference_points[key] = _forecast_plot_point(reference)
            artists.demand_line.set_visible(absolute_visible)
            artists.price_guide.set_visible(absolute_visible)
            artists.base_marker.set_visible(absolute_visible)
        self.relative_zero_vertical.set_visible(visibility.relative_zero)
        self.relative_zero_horizontal.set_visible(visibility.relative_zero)

    def _full_history_bounds(self, view_mode: ViewMode) -> AxisBounds | None:
        if self.envelope is None:
            return None
        return (
            self.envelope.absolute_bounds
            if view_mode is ViewMode.ABSOLUTE
            else self.envelope.relative_bounds
        )

    def _desired_bounds(
        self,
        series: tuple[PlotSeries, PlotSeries, PlotSeries],
        controls: CurveControlState,
        view_mode: ViewMode,
        axis_range_mode: AxisRangeMode,
        p5_reference: ForecastReference | None,
        p30_reference: ForecastReference | None,
    ) -> AxisBounds:
        full_bounds = self._full_history_bounds(view_mode)
        if axis_range_mode is AxisRangeMode.FULL_TARGET_HISTORY and full_bounds is not None:
            return full_bounds
        return current_state_axis_bounds(
            series,
            controls,
            view_mode,
            p5_reference,
            p30_reference,
        )

    def _view_was_manually_changed(self) -> bool:
        if self._applied_bounds is None:
            return False
        x_limits = self.axes.get_xlim()
        y_limits = self.axes.get_ylim()
        expected = self._applied_bounds
        return not all(
            math.isclose(actual, wanted, rel_tol=1e-12, abs_tol=1e-12)
            for actual, wanted in zip(
                (*x_limits, *y_limits),
                (expected.x_min, expected.x_max, expected.y_min, expected.y_max),
                strict=True,
            )
        )

    def _apply_bounds(self, bounds: AxisBounds) -> None:
        self.axes.set_xlim(bounds.x_min, bounds.x_max)
        self.axes.set_ylim(bounds.y_min, bounds.y_max)
        self._applied_bounds = bounds

    def update(
        self,
        series: tuple[PlotSeries, PlotSeries, PlotSeries],
        controls: CurveControlState,
        view_mode: ViewMode,
        *,
        axis_range_mode: AxisRangeMode = AxisRangeMode.FULL_TARGET_HISTORY,
        p5_reference: ForecastReference | None = None,
        p30_reference: ForecastReference | None = None,
        reset_axes: bool = False,
    ) -> None:
        """Update existing artists and apply explicit bounds without autoscaling."""
        mode = ViewMode(view_mode)
        range_mode = AxisRangeMode(axis_range_mode)
        manually_changed = self._view_was_manually_changed()
        mode_changed = mode != self._view_mode or range_mode != self._axis_range_mode

        self._series = {item.key: item for item in series}
        self._controls = controls
        self._p5_reference = p5_reference
        self._p30_reference = p30_reference
        for item in series:
            line = self.lines[item.key]
            line.set_data(
                tuple(point.x for point in item.points),
                tuple(point.y for point in item.points),
            )
            control = controls.get(item.key)
            line.set_visible(control.enabled and control.selected and bool(item.points))
        self._update_forecast_artists(controls, mode, p5_reference, p30_reference)
        self._set_axis_labels(mode)

        bounds = self._desired_bounds(
            series,
            controls,
            mode,
            range_mode,
            p5_reference,
            p30_reference,
        )
        if (
            reset_axes
            or self._applied_bounds is None
            or mode_changed
            or (range_mode is AxisRangeMode.CURRENT_STATE and not manually_changed)
        ):
            self._apply_bounds(bounds)
        self._view_mode = mode
        self._axis_range_mode = range_mode
        self.canvas.draw_idle()

    def reset_axes(self) -> None:
        """Restore the selected full-history or current-state explicit bounds."""
        if self._controls is None or self._view_mode is None or self._axis_range_mode is None:
            return
        series = tuple(self._series[key] for key in ("p5", "p30", "composite"))
        bounds = self._desired_bounds(
            series,
            self._controls,
            self._view_mode,
            self._axis_range_mode,
            self._p5_reference,
            self._p30_reference,
        )
        self._apply_bounds(bounds)
        self.canvas.draw_idle()

    def nearest_visible_point(
        self,
        display_x: float,
        display_y: float,
        *,
        maximum_distance_pixels: float = 12.0,
    ) -> PlotPoint | None:
        nearest: PlotPoint | None = None
        nearest_distance = maximum_distance_pixels
        candidates = [
            (point, self.forecast_artists[key].base_marker.get_visible())
            for key, point in self._reference_points.items()
        ]
        candidates.extend(
            (point, self.lines[key].get_visible())
            for key, item in self._series.items()
            for point in item.points
        )
        for point, visible in candidates:
            if not visible:
                continue
            point_x, point_y = self.axes.transData.transform((point.x, point.y))
            distance = math.hypot(display_x - point_x, display_y - point_y)
            if distance <= nearest_distance:
                nearest = point
                nearest_distance = distance
        return nearest


class CurveWindow:
    """Window 3: browse explicit as-of states for one immutable target."""

    def __init__(
        self,
        master: tk.Misc,
        service: CurveService,
        target_datetime: datetime,
        *,
        region_id: str | None = None,
    ) -> None:
        self.service = service
        self.region_id = validate_region_id(region_id or service.region_id)
        if validate_region_id(service.region_id) != self.region_id:
            raise ValueError(
                f"Curve-window region {self.region_id} does not match "
                f"service region {service.region_id}."
            )
        self.fixed_target = ensure_nem_datetime(target_datetime, name="fixed target")
        self.timeline = FixedTargetTimeline(
            self.fixed_target, service.as_of_states(self.fixed_target)
        )
        # Fetched once per fixed-target window.  This retrospective display
        # context never participates in source selection or CurveBundle.
        self.plot_envelope = service.get_target_plot_envelope(self.fixed_target)
        self.bundle: CurveBundle | None = None
        self.controls = CurveControlState(
            p5=SeriesControl(False, False, "no selected as-of state"),
            p30=SeriesControl(False, False, "no selected as-of state"),
            composite=SeriesControl(False, False, "no selected as-of state"),
        )
        self._pending_index: int | None = None
        self._after_idle_id: str | None = None

        self.window = tk.Toplevel(master)
        self.window.title(
            f"NEM Curve Vintage Explorer — {self.region_id} — {self.fixed_target:%Y-%m-%d %H:%M}"
        )
        self.window.minsize(900, 620)
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(7, weight=1)

        self._build_widgets()
        self._build_chart()
        initial_index = self.timeline.initial_index
        if initial_index is None:
            self.slider.configure(state=tk.DISABLED)
            self.status_var.set("No persisted as-of states are available for this fixed target.")
            self._sync_controls()
        else:
            self.slider_index_var.set(initial_index)
            self._load_index(initial_index)

    def _build_widgets(self) -> None:
        heading = ttk.Label(
            self.window,
            text=(
                f"{self.region_id} fixed target: {format_nem_timestamp(self.fixed_target)} — "
                "NEM time (fixed AEST / UTC+10)"
            ),
        )
        heading.grid(row=0, column=0, sticky="nsew", padx=2, pady=2)
        note = ttk.Label(
            self.window,
            text=(
                "Regional price-response curves only; these are not generator bid stacks, "
                "offer bands, or unit attribution."
            ),
            wraplength=920,
        )
        note.grid(row=1, column=0, sticky="nsew", padx=2, pady=2)

        time_frame = ttk.Frame(self.window)
        time_frame.grid(row=2, column=0, sticky="nsew", padx=2, pady=2)
        time_frame.columnconfigure(1, weight=1)
        time_frame.columnconfigure(3, weight=1)

        self.as_of_var = tk.StringVar(value="unavailable")
        self.minutes_var = tk.StringVar(value="unavailable")
        self.p5_source_var = tk.StringVar(value="P5: unavailable")
        self.p30_source_var = tk.StringVar(value="P30: unavailable")
        self.p30_age_var = tk.StringVar(value="unavailable")
        ttk.Label(time_frame, text="Selected as-of:").grid(
            row=0, column=0, sticky="nsew", padx=2, pady=2
        )
        ttk.Label(time_frame, textvariable=self.as_of_var).grid(
            row=0, column=1, sticky="nsew", padx=2, pady=2
        )
        ttk.Label(time_frame, text="Minutes to target:").grid(
            row=0, column=2, sticky="nsew", padx=2, pady=2
        )
        ttk.Label(time_frame, textvariable=self.minutes_var).grid(
            row=0, column=3, sticky="nsew", padx=2, pady=2
        )
        ttk.Label(time_frame, textvariable=self.p5_source_var, wraplength=920).grid(
            row=1, column=0, columnspan=4, sticky="nsew", padx=2, pady=2
        )
        ttk.Label(time_frame, textvariable=self.p30_source_var, wraplength=920).grid(
            row=2, column=0, columnspan=4, sticky="nsew", padx=2, pady=2
        )
        ttk.Label(time_frame, text="P30 source age at selected as-of:").grid(
            row=3, column=0, sticky="nsew", padx=2, pady=2
        )
        ttk.Label(time_frame, textvariable=self.p30_age_var).grid(
            row=3, column=1, columnspan=3, sticky="nsew", padx=2, pady=2
        )

        slider_to = max(1, len(self.timeline.as_of_states) - 1)
        self.slider_index_var = tk.IntVar(value=0)
        self.slider = tk.Scale(
            time_frame,
            from_=0,
            to=slider_to,
            resolution=1,
            showvalue=False,
            orient=tk.HORIZONTAL,
            variable=self.slider_index_var,
            command=self._on_slider,
        )
        self.slider.grid(row=4, column=0, columnspan=4, sticky="nsew", padx=2, pady=2)
        if len(self.timeline.as_of_states) <= 1:
            self.slider.configure(state=tk.DISABLED)

        controls_frame = ttk.Frame(self.window)
        controls_frame.grid(row=3, column=0, sticky="nsew", padx=2, pady=2)
        controls_frame.columnconfigure(9, weight=1)
        self.p5_var = tk.BooleanVar(value=False)
        self.p30_var = tk.BooleanVar(value=False)
        self.composite_var = tk.BooleanVar(value=False)
        self.p5_check = ttk.Checkbutton(
            controls_frame,
            text="P5 observed",
            variable=self.p5_var,
            command=lambda: self._on_series_toggle("p5"),
        )
        self.p30_check = ttk.Checkbutton(
            controls_frame,
            text="P30 observed",
            variable=self.p30_var,
            command=lambda: self._on_series_toggle("p30"),
        )
        self.composite_check = ttk.Checkbutton(
            controls_frame,
            text="Composite derived",
            variable=self.composite_var,
            command=lambda: self._on_series_toggle("composite"),
        )
        self.p5_check.grid(row=0, column=0, sticky="nsew", padx=2, pady=2)
        self.p30_check.grid(row=0, column=1, sticky="nsew", padx=2, pady=2)
        self.composite_check.grid(row=0, column=2, sticky="nsew", padx=2, pady=2)
        self.composite_only_button = ttk.Button(
            controls_frame, text="Composite only", command=self._on_composite_only
        )
        self.composite_only_button.grid(row=0, column=3, sticky="nsew", padx=2, pady=2)
        self.view_var = tk.StringVar(value=ViewMode.ABSOLUTE.value)
        ttk.Radiobutton(
            controls_frame,
            text="Absolute",
            value=ViewMode.ABSOLUTE.value,
            variable=self.view_var,
            command=self._on_view_changed,
        ).grid(row=0, column=4, sticky="nsew", padx=2, pady=2)
        ttk.Radiobutton(
            controls_frame,
            text="Relative diagnostic",
            value=ViewMode.RELATIVE.value,
            variable=self.view_var,
            command=self._on_view_changed,
        ).grid(row=0, column=5, sticky="nsew", padx=2, pady=2)

        self.axis_range_var = tk.StringVar(value=AxisRangeMode.FULL_TARGET_HISTORY.value)
        ttk.Label(controls_frame, text="Axes:").grid(row=1, column=0, sticky="nsew", padx=2, pady=2)
        ttk.Radiobutton(
            controls_frame,
            text="Full target history",
            value=AxisRangeMode.FULL_TARGET_HISTORY.value,
            variable=self.axis_range_var,
            command=self._on_axis_range_changed,
        ).grid(row=1, column=1, columnspan=2, sticky="nsew", padx=2, pady=2)
        ttk.Radiobutton(
            controls_frame,
            text="Current state",
            value=AxisRangeMode.CURRENT_STATE.value,
            variable=self.axis_range_var,
            command=self._on_axis_range_changed,
        ).grid(row=1, column=3, columnspan=2, sticky="nsew", padx=2, pady=2)
        ttk.Button(controls_frame, text="Reset axes", command=self._on_reset_axes).grid(
            row=1, column=5, sticky="nsew", padx=2, pady=2
        )

        self.axis_context_var = tk.StringVar(value=FULL_HISTORY_NOTE)
        ttk.Label(
            self.window,
            textvariable=self.axis_context_var,
            wraplength=1000,
        ).grid(row=4, column=0, sticky="nsew", padx=2, pady=2)

        self.forecast_var = tk.StringVar(
            value=(
                "Base forecasts    P5: no selected as-of state    "
                "P30: no selected as-of state    "
                "Composite anchor: P5 forecast base unavailable"
            )
        )
        ttk.Label(
            self.window,
            textvariable=self.forecast_var,
            wraplength=1000,
        ).grid(row=5, column=0, sticky="nsew", padx=2, pady=2)

        self.status_var = tk.StringVar(value="Loading selected state…")
        ttk.Label(self.window, textvariable=self.status_var, wraplength=1000).grid(
            row=6, column=0, sticky="nsew", padx=2, pady=2
        )

        self.chart_frame = ttk.Frame(self.window)
        self.chart_frame.grid(row=7, column=0, sticky="nsew", padx=2, pady=2)
        self.chart_frame.columnconfigure(0, weight=1)
        self.chart_frame.rowconfigure(0, weight=1)

        self.detail_text = tk.Text(self.window, height=4, wrap=tk.WORD)
        self.detail_text.grid(row=8, column=0, sticky="nsew", padx=2, pady=2)
        self._set_detail("Click a plotted point to inspect its provenance.")

    def _build_chart(self) -> None:
        # The Tk backend is intentionally imported only while constructing a
        # real curve window, so state tests do not require a display backend.
        from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
        from matplotlib.figure import Figure

        self.figure = Figure(figsize=(8.0, 4.2), constrained_layout=True)
        axes = self.figure.add_subplot(111)
        self.canvas = FigureCanvasTkAgg(self.figure, master=self.chart_frame)
        self.canvas.get_tk_widget().grid(row=0, column=0, sticky="nsew", padx=2, pady=2)
        self.chart = CurveChart(
            axes,
            self.canvas,
            self.plot_envelope,
            region_id=self.region_id,
        )
        self.canvas.mpl_connect("button_press_event", self._on_chart_click)

    def _on_slider(self, raw_value: str) -> None:
        if not self.timeline.as_of_states:
            return
        index = snap_slider_index(raw_value, len(self.timeline.as_of_states))
        self.slider_index_var.set(index)
        self._pending_index = index
        if self._after_idle_id is None:
            self._after_idle_id = self.window.after_idle(self._apply_pending_index)

    def _apply_pending_index(self) -> None:
        self._after_idle_id = None
        if self._pending_index is None:
            return
        index = self._pending_index
        self._pending_index = None
        self._load_index(index)

    def _load_index(self, index: int) -> None:
        as_of = self.timeline.state_at(index)
        # An exact persisted state failing at this boundary is fatal to browsing.
        try:
            bundle = self.service.get_curve_bundle(self.fixed_target, as_of)
        except Exception as exc:
            self.status_var.set(f"Unable to load exact curve state: {exc}")
            messagebox.showerror("Curve state error", str(exc), parent=self.window)
            return
        if bundle.target_datetime != self.fixed_target:
            messagebox.showerror(
                "Curve state error",
                "The service returned a bundle for a different fixed target.",
                parent=self.window,
            )
            return
        if validate_region_id(bundle.region_id) != self.region_id:
            messagebox.showerror(
                "Curve state error",
                "The service returned a bundle for a different fixed region.",
                parent=self.window,
            )
            return
        self.bundle = bundle
        self.controls = control_state_for_bundle(bundle, self.controls)
        self.as_of_var.set(format_nem_timestamp(bundle.as_of_datetime))
        self.minutes_var.set(f"{bundle.minutes_to_target:.2f}")
        self.p5_source_var.set(format_source_selection("P5 source", bundle.p5_selection))
        self.p30_source_var.set(format_source_selection("P30 source", bundle.p30_selection))
        self.p30_age_var.set(format_source_age(bundle.p30_selection.source_age_seconds))
        self.forecast_var.set(format_forecast_readout(bundle))
        self.status_var.set(format_bundle_status(bundle, self.controls))
        self._sync_controls()
        self._update_chart()
        self._set_detail("Click a plotted point to inspect its provenance.")

    def _sync_controls(self) -> None:
        controls = (
            (self.controls.p5, self.p5_var, self.p5_check),
            (self.controls.p30, self.p30_var, self.p30_check),
            (self.controls.composite, self.composite_var, self.composite_check),
        )
        for control, variable, widget in controls:
            variable.set(control.selected)
            widget.configure(state=tk.NORMAL if control.enabled else tk.DISABLED)
        self.composite_only_button.configure(
            state=tk.NORMAL if self.controls.composite.enabled else tk.DISABLED
        )

    def _on_series_toggle(self, series: SeriesName) -> None:
        variable = {
            "p5": self.p5_var,
            "p30": self.p30_var,
            "composite": self.composite_var,
        }[series]
        self.controls = self.controls.with_selection(series, variable.get())
        self._sync_controls()
        self._update_chart()

    def _on_composite_only(self) -> None:
        self.controls = composite_only_visibility(self.controls)
        self._sync_controls()
        self._update_chart()

    def _on_view_changed(self) -> None:
        self._update_chart(reset_axes=True)

    def _on_axis_range_changed(self) -> None:
        mode = AxisRangeMode(self.axis_range_var.get())
        self.axis_context_var.set(
            FULL_HISTORY_NOTE
            if mode is AxisRangeMode.FULL_TARGET_HISTORY
            else "Axes fit to currently visible curve data; curve data remain as-of correct."
        )
        self._update_chart(reset_axes=True)

    def _on_reset_axes(self) -> None:
        self.chart.reset_axes()

    def _update_chart(self, *, reset_axes: bool = False) -> None:
        if self.bundle is None:
            return
        view_mode = ViewMode(self.view_var.get())
        self.chart.update(
            plot_series_for_bundle(self.bundle, view_mode),
            self.controls,
            view_mode,
            axis_range_mode=AxisRangeMode(self.axis_range_var.get()),
            p5_reference=self.bundle.p5_forecast_reference,
            p30_reference=self.bundle.p30_forecast_reference,
            reset_axes=reset_axes,
        )

    def _on_chart_click(self, event: MouseEvent) -> None:
        if event.inaxes is not self.chart.axes or event.x is None or event.y is None:
            return
        point = self.chart.nearest_visible_point(float(event.x), float(event.y))
        if point is not None:
            self._set_detail(format_point_detail(point))

    def _set_detail(self, value: str) -> None:
        self.detail_text.configure(state=tk.NORMAL)
        self.detail_text.delete("1.0", tk.END)
        self.detail_text.insert("1.0", value)
        self.detail_text.configure(state=tk.DISABLED)
