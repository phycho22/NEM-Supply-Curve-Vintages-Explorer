"""Immutable domain models shared at explicit application boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from enum import StrEnum
from pathlib import Path


class Product(StrEnum):
    P5 = "P5"
    P30 = "P30"


class PointOrigin(StrEnum):
    P5_DIRECT = "P5_DIRECT"
    P30_DIRECT = "P30_DIRECT"
    P30_DERIVED_ON_P5_BASE = "P30_DERIVED_ON_P5_BASE"


class AvailabilityBasis(StrEnum):
    PUBLICATION_TIMESTAMP = "PUBLICATION_TIMESTAMP"
    ARCHIVE_FILENAME_TIMESTAMP = "ARCHIVE_FILENAME_TIMESTAMP"
    LASTCHANGED_PROXY = "LASTCHANGED_PROXY"


class CurveAvailabilityStatus(StrEnum):
    AVAILABLE = "AVAILABLE"
    P5_NOT_YET_AVAILABLE = "P5_NOT_YET_AVAILABLE"
    NO_NATIVE_P30_TARGET = "NO_NATIVE_P30_TARGET"
    NO_ELIGIBLE_SOURCE = "NO_ELIGIBLE_SOURCE"
    SOURCE_QUALITY_FAILED = "SOURCE_QUALITY_FAILED"
    TIMING_REJECTED = "TIMING_REJECTED"


class CurveQualityStatus(StrEnum):
    VALID = "VALID"
    SUSPICIOUS = "SUSPICIOUS"
    INCOMPLETE = "INCOMPLETE"
    FAILED = "FAILED"


class FusionStatus(StrEnum):
    COMPOSITE_AVAILABLE_UNCALIBRATED = "COMPOSITE_AVAILABLE_UNCALIBRATED"
    P5_NOT_YET_AVAILABLE = "P5_NOT_YET_AVAILABLE"
    NO_NATIVE_P30_TARGET = "NO_NATIVE_P30_TARGET"
    MISSING_P5_ANCHOR = "MISSING_P5_ANCHOR"
    INCOMPLETE_P5_SCENARIO_SET = "INCOMPLETE_P5_SCENARIO_SET"
    INCOMPLETE_P30_SCENARIO_SET = "INCOMPLETE_P30_SCENARIO_SET"
    SOURCE_QUALITY_FAILED = "SOURCE_QUALITY_FAILED"
    TIMING_MISMATCH = "TIMING_MISMATCH"
    CASE_ALIGNMENT_INVALID = "CASE_ALIGNMENT_INVALID"
    CALIBRATED_DISAGREEMENT_RULE_FAILED = "CALIBRATED_DISAGREEMENT_RULE_FAILED"


class BuildStatus(StrEnum):
    RUNNING = "RUNNING"
    SUCCESS = "SUCCESS"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class SourceArtifact:
    url: str
    archive_name: str
    local_path: Path
    product: Product
    source_table: str
    historical_available_at: datetime | None
    availability_basis: AvailabilityBasis | None
    size: int | None = None
    sha256: str | None = None
    retrieved_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SourceMember:
    source_id: int | None
    artifact: SourceArtifact
    member_name: str
    source_table: str
    table_version: int | None
    row_count: int = 0


@dataclass(frozen=True, slots=True)
class ScenarioOffset:
    product: Product
    effective_version: str
    effective_from: datetime | None
    effective_to: datetime | None
    scenario_id: str
    region_id: str
    delta_mw: float
    source_id: int | None
    source_member: str
    source_row: int


@dataclass(frozen=True, slots=True)
class NativeCurvePoint:
    point_id: int | None
    vintage_id: int | None
    scenario_id: str | None
    shock_mw: float
    absolute_requirement_mw: float
    price_per_mwh: float
    relative_price_per_mwh: float
    is_base: bool
    origin: PointOrigin
    quality_status: CurveQualityStatus
    source_id: int | None
    source_member: str
    source_row: int
    source_column: str
    source_point_key: str


@dataclass(frozen=True, slots=True)
class NativeCurve:
    vintage_id: int | None
    product: Product
    target_datetime: datetime
    available_at: datetime
    availability_basis: AvailabilityBasis
    run_id: str
    run_timestamp: datetime
    region_id: str
    intervention: int
    base_requirement_mw: float | None
    base_rrp_per_mwh: float | None
    points: tuple[NativeCurvePoint, ...]
    quality_status: CurveQualityStatus
    unavailable_reason: str | None
    base_source_id: int | None
    sensitivity_source_id: int | None
    timing_warning: str | None = None

    @property
    def support_mw(self) -> tuple[float, float] | None:
        if not self.points:
            return None
        shocks = tuple(point.shock_mw for point in self.points)
        return min(shocks), max(shocks)


@dataclass(frozen=True, slots=True)
class NativePointReference:
    native_point_id: int
    lineage_role: str


@dataclass(frozen=True, slots=True)
class DerivedCurvePoint:
    point_id: int | None
    ordinal: int
    shock_mw: float
    absolute_requirement_mw: float
    absolute_price_per_mwh: float
    relative_price_per_mwh: float
    origin: PointOrigin
    source_p5_vintage_id: int
    source_p30_vintage_id: int
    source_points: tuple[NativePointReference, ...]
    method_version: str


@dataclass(frozen=True, slots=True)
class DerivedCurve:
    derived_curve_id: int | None
    method_version: str
    status: FusionStatus
    failure_reason: str | None
    source_p5_vintage_id: int | None
    source_p30_vintage_id: int | None
    points: tuple[DerivedCurvePoint, ...]
    support_mw: tuple[float, float] | None


@dataclass(frozen=True, slots=True)
class SourceSelection:
    product: Product
    availability_status: CurveAvailabilityStatus
    vintage_id: int | None
    available_at: datetime | None
    availability_basis: AvailabilityBasis | None
    run_id: str | None
    source_age_seconds: int | None
    unavailable_reason: str | None


@dataclass(frozen=True, slots=True)
class CurveDiagnostics:
    p5_p30_gap_minus_200: float | None
    p5_p30_gap_plus_200: float | None
    p5_complete: bool
    p30_complete: bool
    timing_warnings: tuple[str, ...]
    source_quality_messages: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ForecastReference:
    """One native product's exact zero-shock forecast point."""

    product: Product
    requirement_mw: float
    price_per_mwh: float
    delta_mw: float
    native_curve_point_id: int
    source_vintage_id: int
    source_available_at: datetime
    availability_basis: AvailabilityBasis
    run_or_case_id: str
    quality_status: CurveQualityStatus


@dataclass(frozen=True, slots=True)
class AxisBounds:
    """Finite, padded bounds for one Matplotlib coordinate mode."""

    x_min: float
    x_max: float
    y_min: float
    y_max: float


@dataclass(frozen=True, slots=True)
class TargetPlotEnvelope:
    """Display-only bounds over referenced history for one exact target."""

    target_datetime: datetime
    absolute_bounds: AxisBounds
    relative_bounds: AxisBounds
    asof_state_count: int
    distinct_p5_vintage_count: int
    distinct_p30_vintage_count: int
    successful_composite_count: int
    composite_method_version: str
    scope: str


@dataclass(frozen=True, slots=True)
class CurveBundle:
    target_datetime: datetime
    as_of_datetime: datetime
    minutes_to_target: float
    target_p30_compatible: bool
    region_id: str
    p5_selection: SourceSelection
    p30_selection: SourceSelection
    p5_curve: NativeCurve | None
    p30_curve: NativeCurve | None
    composite_curve: DerivedCurve
    diagnostics: CurveDiagnostics
    p5_forecast_reference: ForecastReference | None = None
    p30_forecast_reference: ForecastReference | None = None
    p5_forecast_reference_unavailable_reason: str | None = None
    p30_forecast_reference_unavailable_reason: str | None = None


@dataclass(frozen=True, slots=True)
class BuildWarning:
    code: str
    message: str
    source: str | None = None
    target_datetime: datetime | None = None


@dataclass(frozen=True, slots=True)
class BuildResult:
    delivery_date: date
    region_id: str
    derived_source_start: date
    derived_source_end: date
    source_file_count: int
    source_member_count: int
    source_record_count: int
    target_count: int
    p5_vintage_count: int
    p30_vintage_count: int
    native_point_count: int
    as_of_state_count: int
    composite_available_count: int
    fusion_failure_count: int
    warning_count: int
    rejection_count: int
    manifest_path: Path
    database_path: Path
    status: BuildStatus
    summary: str
