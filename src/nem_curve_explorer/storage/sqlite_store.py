"""Explicit SQLite persistence for canonical source, curve, and lineage records.

SQLite is the authoritative processed-data layer.  This module deliberately
contains no archive parsing, source discovery, curve economics, or UI state.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from math import isfinite
from pathlib import Path
from typing import Final

from nem_curve_explorer.config import (
    NEM_TIMEZONE,
    ensure_nem_datetime,
    is_native_p30_target,
    parse_nem_datetime,
    to_nem_iso,
)
from nem_curve_explorer.models import (
    AvailabilityBasis,
    BuildResult,
    BuildStatus,
    BuildWarning,
    CurveAvailabilityStatus,
    CurveQualityStatus,
    DerivedCurve,
    DerivedCurvePoint,
    FusionStatus,
    NativeCurve,
    NativeCurvePoint,
    NativePointReference,
    PointOrigin,
    Product,
    ScenarioOffset,
    SourceMember,
)

SCHEMA_VERSION: Final = "2"
MANIFEST_SCHEMA_VERSION: Final = "1"
SUPPORTED_MANIFEST_DATABASE_SCHEMA_VERSIONS: Final[frozenset[str]] = frozenset(
    {"1", SCHEMA_VERSION}
)
_SCHEMA_PATH: Final = Path(__file__).with_name("schema.sql")

EXPECTED_INDEXES: Final[frozenset[str]] = frozenset(
    {
        "idx_asof_state_p30_vintage",
        "idx_asof_state_p5_vintage",
        "idx_asof_state_target_asof",
        "idx_build_run_available_day",
        "idx_build_source_file_source",
        "idx_build_warning_run",
        "idx_curve_point_source",
        "idx_curve_point_vintage",
        "idx_curve_vintage_base_source",
        "idx_curve_vintage_product_run",
        "idx_curve_vintage_product_target_available",
        "idx_curve_vintage_sensitivity_source",
        "idx_curve_vintage_target_product_available",
        "idx_derived_curve_asof_method",
        "idx_derived_curve_p30_vintage",
        "idx_derived_curve_p5_vintage",
        "idx_derived_point_curve",
        "idx_derived_point_p30_vintage",
        "idx_derived_point_p5_vintage",
        "idx_derived_point_source_native",
        "idx_scenario_offset_effective",
        "idx_scenario_offset_lookup",
        "idx_scenario_offset_source",
        "idx_source_file_checksum",
        "idx_source_file_table",
        "idx_source_rejection_run_reason",
    }
)

_COUNT_TABLES: Final[tuple[str, ...]] = (
    "build_run",
    "source_file",
    "build_source_file",
    "scenario_offset",
    "curve_vintage",
    "curve_point",
    "asof_state",
    "derived_curve",
    "derived_point",
    "derived_point_source",
    "build_warning",
    "source_rejection",
)

_SCHEMA_V1_TO_V2: Final = """
BEGIN IMMEDIATE;

CREATE TABLE build_run_v2 (
    build_run_id INTEGER PRIMARY KEY,
    delivery_date TEXT NOT NULL CHECK (
        length(delivery_date) = 10
        AND delivery_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'
    ),
    region_id TEXT NOT NULL CHECK (
        region_id IN ('NSW1', 'QLD1', 'VIC1', 'SA1', 'TAS1')
    ),
    started_at TEXT NOT NULL CHECK (started_at LIKE '%+10:00'),
    finished_at TEXT CHECK (finished_at IS NULL OR finished_at LIKE '%+10:00'),
    status TEXT NOT NULL CHECK (status IN ('RUNNING', 'SUCCESS', 'FAILED')),
    derived_source_start TEXT NOT NULL CHECK (length(derived_source_start) = 10),
    derived_source_end TEXT NOT NULL CHECK (length(derived_source_end) = 10),
    manifest_path TEXT NOT NULL,
    database_path TEXT NOT NULL,
    source_file_count INTEGER NOT NULL DEFAULT 0 CHECK (source_file_count >= 0),
    source_member_count INTEGER NOT NULL DEFAULT 0 CHECK (source_member_count >= 0),
    source_record_count INTEGER NOT NULL DEFAULT 0 CHECK (source_record_count >= 0),
    target_count INTEGER NOT NULL DEFAULT 0 CHECK (target_count >= 0),
    p5_vintage_count INTEGER NOT NULL DEFAULT 0 CHECK (p5_vintage_count >= 0),
    p30_vintage_count INTEGER NOT NULL DEFAULT 0 CHECK (p30_vintage_count >= 0),
    native_point_count INTEGER NOT NULL DEFAULT 0 CHECK (native_point_count >= 0),
    as_of_state_count INTEGER NOT NULL DEFAULT 0 CHECK (as_of_state_count >= 0),
    composite_available_count INTEGER NOT NULL DEFAULT 0 CHECK (composite_available_count >= 0),
    warning_count INTEGER NOT NULL DEFAULT 0 CHECK (warning_count >= 0),
    rejection_count INTEGER NOT NULL DEFAULT 0 CHECK (rejection_count >= 0),
    fusion_failure_count INTEGER NOT NULL DEFAULT 0 CHECK (fusion_failure_count >= 0),
    summary TEXT NOT NULL DEFAULT '',
    CHECK (derived_source_start <= derived_source_end),
    CHECK (
        (status = 'RUNNING' AND finished_at IS NULL)
        OR (status IN ('SUCCESS', 'FAILED') AND finished_at IS NOT NULL)
    )
) STRICT;

INSERT INTO build_run_v2 (
    build_run_id, delivery_date, region_id, started_at, finished_at, status,
    derived_source_start, derived_source_end, manifest_path, database_path,
    source_file_count, source_member_count, source_record_count, target_count,
    p5_vintage_count, p30_vintage_count, native_point_count, as_of_state_count,
    composite_available_count, warning_count, rejection_count, fusion_failure_count, summary
)
SELECT
    build_run_id, delivery_date, region_id, started_at, finished_at, status,
    derived_source_start, derived_source_end, manifest_path, database_path,
    source_file_count, source_member_count, source_record_count, target_count,
    p5_vintage_count, p30_vintage_count, native_point_count, as_of_state_count,
    composite_available_count, warning_count, rejection_count, fusion_failure_count, summary
FROM build_run;

CREATE TABLE curve_vintage_v2 (
    vintage_id INTEGER PRIMARY KEY,
    product TEXT NOT NULL CHECK (product IN ('P5', 'P30')),
    run_id TEXT NOT NULL CHECK (length(run_id) > 0),
    run_timestamp TEXT NOT NULL CHECK (run_timestamp LIKE '%+10:00'),
    available_at TEXT NOT NULL CHECK (available_at LIKE '%+10:00'),
    availability_basis TEXT NOT NULL CHECK (
        availability_basis IN (
            'PUBLICATION_TIMESTAMP',
            'ARCHIVE_FILENAME_TIMESTAMP',
            'LASTCHANGED_PROXY'
        )
    ),
    target_datetime TEXT NOT NULL CHECK (target_datetime LIKE '%+10:00'),
    region_id TEXT NOT NULL CHECK (
        region_id IN ('NSW1', 'QLD1', 'VIC1', 'SA1', 'TAS1')
    ),
    intervention INTEGER NOT NULL CHECK (intervention IN (0, 1)),
    base_requirement_mw REAL,
    base_rrp_per_mwh REAL,
    quality_status TEXT NOT NULL CHECK (
        quality_status IN ('VALID', 'SUSPICIOUS', 'INCOMPLETE', 'FAILED')
    ),
    unavailable_reason TEXT,
    timing_warning TEXT,
    base_source_id INTEGER REFERENCES source_file(source_id) ON DELETE RESTRICT,
    sensitivity_source_id INTEGER REFERENCES source_file(source_id) ON DELETE RESTRICT,
    UNIQUE (product, run_id, run_timestamp, target_datetime, region_id, intervention)
) STRICT;

INSERT INTO curve_vintage_v2 (
    vintage_id, product, run_id, run_timestamp, available_at, availability_basis,
    target_datetime, region_id, intervention, base_requirement_mw, base_rrp_per_mwh,
    quality_status, unavailable_reason, timing_warning, base_source_id, sensitivity_source_id
)
SELECT
    vintage_id, product, run_id, run_timestamp, available_at, availability_basis,
    target_datetime, region_id, intervention, base_requirement_mw, base_rrp_per_mwh,
    quality_status, unavailable_reason, timing_warning, base_source_id, sensitivity_source_id
FROM curve_vintage;

CREATE TABLE asof_state_v2 (
    asof_state_id INTEGER PRIMARY KEY,
    region_id TEXT NOT NULL CHECK (
        region_id IN ('NSW1', 'QLD1', 'VIC1', 'SA1', 'TAS1')
    ),
    target_datetime TEXT NOT NULL CHECK (target_datetime LIKE '%+10:00'),
    as_of_datetime TEXT NOT NULL CHECK (as_of_datetime LIKE '%+10:00'),
    latest_p5_vintage_id INTEGER REFERENCES curve_vintage(vintage_id) ON DELETE RESTRICT,
    latest_p30_vintage_id INTEGER REFERENCES curve_vintage(vintage_id) ON DELETE RESTRICT,
    native_target_compatible INTEGER NOT NULL CHECK (native_target_compatible IN (0, 1)),
    availability_status TEXT NOT NULL CHECK (
        availability_status IN (
            'AVAILABLE',
            'P5_NOT_YET_AVAILABLE',
            'NO_NATIVE_P30_TARGET',
            'NO_ELIGIBLE_SOURCE',
            'SOURCE_QUALITY_FAILED',
            'TIMING_REJECTED'
        )
    ),
    UNIQUE (region_id, target_datetime, as_of_datetime),
    CHECK (as_of_datetime < target_datetime),
    CHECK (native_target_compatible = 1 OR latest_p30_vintage_id IS NULL)
) STRICT;

INSERT INTO asof_state_v2 (
    asof_state_id, region_id, target_datetime, as_of_datetime,
    latest_p5_vintage_id, latest_p30_vintage_id,
    native_target_compatible, availability_status
)
SELECT
    asof_state_id, region_id, target_datetime, as_of_datetime,
    latest_p5_vintage_id, latest_p30_vintage_id,
    native_target_compatible, availability_status
FROM asof_state;

DROP TABLE asof_state;
DROP TABLE curve_vintage;
DROP TABLE build_run;

ALTER TABLE build_run_v2 RENAME TO build_run;
ALTER TABLE curve_vintage_v2 RENAME TO curve_vintage;
ALTER TABLE asof_state_v2 RENAME TO asof_state;
"""


class StorageError(RuntimeError):
    """Base exception for a storage invariant failure."""


class StorageConflictError(StorageError):
    """An immutable natural key was seen again with different values."""


class RecordNotFoundError(StorageError):
    """A requested canonical record does not exist."""


class AmbiguousSourceSelectionError(StorageError):
    """More than one vintage is tied for latest eligibility."""


@dataclass(frozen=True, slots=True)
class StoredSourceFile:
    source_id: int
    url: str
    local_path: Path
    archive_name: str
    member_name: str
    product: Product
    source_table: str
    table_version: int | None
    content_length: int | None
    size_bytes: int | None
    sha256: str
    historical_available_at: datetime | None
    availability_basis: AvailabilityBasis | None
    retrieved_at: datetime
    parser_version: str
    row_count: int


@dataclass(frozen=True, slots=True)
class AsofStateRecord:
    asof_state_id: int
    region_id: str
    target_datetime: datetime
    as_of_datetime: datetime
    latest_p5_vintage_id: int | None
    latest_p30_vintage_id: int | None
    native_target_compatible: bool
    availability_status: CurveAvailabilityStatus


@dataclass(frozen=True, slots=True)
class AsofStateWrite:
    target_datetime: datetime
    as_of_datetime: datetime
    latest_p5_vintage_id: int | None
    latest_p30_vintage_id: int | None
    native_target_compatible: bool
    availability_status: CurveAvailabilityStatus
    region_id: str = "NSW1"


@dataclass(frozen=True, slots=True)
class TargetPlotPointRecord:
    """Stored coordinates needed to calculate a target-specific plot envelope."""

    product: Product | None
    absolute_requirement_mw: float
    absolute_price_per_mwh: float
    shock_mw: float
    relative_price_per_mwh: float


@dataclass(frozen=True, slots=True)
class TargetPlotHistory:
    """Bounded plot history selected by exact target references."""

    asof_state_count: int
    p5_vintage_ids: tuple[int, ...]
    p30_vintage_ids: tuple[int, ...]
    native_points: tuple[TargetPlotPointRecord, ...]
    derived_points: tuple[TargetPlotPointRecord, ...]
    successful_composite_count: int


@dataclass(frozen=True, slots=True)
class DerivedCurveWrite:
    asof_state_id: int
    curve: DerivedCurve
    gap_minus_200: float | None
    gap_plus_200: float | None
    created_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class BuildRunRecord:
    build_run_id: int
    delivery_date: date
    region_id: str
    started_at: datetime
    finished_at: datetime | None
    status: BuildStatus
    derived_source_start: date
    derived_source_end: date
    manifest_path: Path
    database_path: Path
    source_file_count: int
    source_member_count: int
    source_record_count: int
    target_count: int
    p5_vintage_count: int
    p30_vintage_count: int
    native_point_count: int
    as_of_state_count: int
    composite_available_count: int
    warning_count: int
    rejection_count: int
    fusion_failure_count: int
    summary: str


@dataclass(frozen=True, slots=True)
class IntegrityReport:
    integrity_messages: tuple[str, ...]
    foreign_key_violations: tuple[tuple[object, ...], ...]
    duplicate_counts: Mapping[str, int]
    orphan_counts: Mapping[str, int]
    missing_indexes: tuple[str, ...]
    foreign_keys_enabled: bool

    @property
    def ok(self) -> bool:
        return (
            self.integrity_messages == ("ok",)
            and self.foreign_keys_enabled
            and not self.foreign_key_violations
            and not any(self.duplicate_counts.values())
            and not any(self.orphan_counts.values())
            and not self.missing_indexes
        )


def _optional_iso(value: datetime | None) -> str | None:
    return None if value is None else to_nem_iso(value)


def _now_iso() -> str:
    return to_nem_iso(datetime.now(tz=NEM_TIMEZONE))


def _parse_optional_datetime(value: str | None) -> datetime | None:
    return None if value is None else parse_nem_datetime(value)


def _require_finite(value: float, *, name: str) -> float:
    result = float(value)
    if not isfinite(result):
        raise ValueError(f"{name} must be finite")
    return result


def _row_matches(row: sqlite3.Row, expected: Mapping[str, object]) -> bool:
    return all(row[key] == value for key, value in expected.items())


class SQLiteStore:
    """Open short-lived SQLite connections around explicit transactions."""

    def __init__(self, database_path: str | Path) -> None:
        self.database_path = Path(database_path).expanduser().resolve()

    @contextmanager
    def connection(self, *, read_only: bool = False) -> Iterator[sqlite3.Connection]:
        """Yield one configured connection; connections are never shared by threads."""
        if read_only:
            if not self.database_path.is_file():
                raise FileNotFoundError(self.database_path)
            database = f"{self.database_path.as_uri()}?mode=ro"
            connection = sqlite3.connect(database, uri=True, timeout=30.0)
        else:
            self.database_path.parent.mkdir(parents=True, exist_ok=True)
            connection = sqlite3.connect(self.database_path, timeout=30.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 5000")
        if not read_only:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute("PRAGMA synchronous = NORMAL")
        try:
            yield connection
        finally:
            connection.close()

    def initialize(self) -> None:
        """Create, migrate, and validate the deterministic schema."""
        schema = _SCHEMA_PATH.read_text(encoding="utf-8")
        with self.connection() as connection:
            schema_table = connection.execute(
                "SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'schema_meta'"
            ).fetchone()
            if schema_table is None:
                connection.executescript(schema)
            else:
                row = connection.execute(
                    "SELECT meta_value FROM schema_meta WHERE meta_key = ?",
                    ("schema_version",),
                ).fetchone()
                found = None if row is None else str(row["meta_value"])
                if found == "1":
                    self._migrate_v1_to_v2(connection)
                elif found != SCHEMA_VERSION:
                    raise StorageError(
                        f"Unsupported database schema version {found!r}; expected {SCHEMA_VERSION}"
                    )
                connection.executescript(schema)
            row = connection.execute(
                "SELECT meta_value FROM schema_meta WHERE meta_key = ?",
                ("schema_version",),
            ).fetchone()
            if row is None or row["meta_value"] != SCHEMA_VERSION:
                found = None if row is None else row["meta_value"]
                raise StorageError(
                    f"Unsupported database schema version {found!r}; expected {SCHEMA_VERSION}"
                )
            integrity = tuple(
                str(item[0]) for item in connection.execute("PRAGMA integrity_check").fetchall()
            )
            foreign_key_violations = connection.execute("PRAGMA foreign_key_check").fetchall()
            if integrity != ("ok",) or foreign_key_violations:
                raise StorageError(
                    "Database schema validation failed after initialization: "
                    f"integrity={integrity!r}, foreign_keys={len(foreign_key_violations)}"
                )

    @staticmethod
    def _migrate_v1_to_v2(connection: sqlite3.Connection) -> None:
        """Widen region constraints while preserving every parent ID and child FK."""
        connection.commit()
        connection.execute("PRAGMA foreign_keys = OFF")
        if int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 0:
            raise StorageError("Could not disable foreign keys for schema-v2 migration")
        try:
            connection.executescript(_SCHEMA_V1_TO_V2)
            foreign_key_violations = connection.execute("PRAGMA foreign_key_check").fetchall()
            integrity = tuple(
                str(item[0]) for item in connection.execute("PRAGMA integrity_check").fetchall()
            )
            if foreign_key_violations or integrity != ("ok",):
                raise StorageError(
                    "Schema-v2 migration validation failed: "
                    f"integrity={integrity!r}, foreign_keys={len(foreign_key_violations)}"
                )
            connection.execute(
                "UPDATE schema_meta SET meta_value = ? WHERE meta_key = ?",
                (SCHEMA_VERSION, "schema_version"),
            )
            connection.execute(
                """
                INSERT INTO schema_meta (meta_key, meta_value) VALUES (?, ?)
                ON CONFLICT(meta_key) DO UPDATE SET meta_value = excluded.meta_value
                """,
                ("application_name", "NEM Curve Vintage Explorer"),
            )
            connection.commit()
        except BaseException:
            if connection.in_transaction:
                connection.rollback()
            raise
        finally:
            connection.execute("PRAGMA foreign_keys = ON")
        if int(connection.execute("PRAGMA foreign_keys").fetchone()[0]) != 1:
            raise StorageError("Foreign keys were not re-enabled after schema-v2 migration")

    def schema_version(self) -> str:
        with self.connection(read_only=True) as connection:
            row = connection.execute(
                "SELECT meta_value FROM schema_meta WHERE meta_key = ?",
                ("schema_version",),
            ).fetchone()
        if row is None:
            raise StorageError("Database has no schema version")
        return str(row["meta_value"])

    def start_build(
        self,
        *,
        delivery_date: date,
        region_id: str,
        derived_source_start: date,
        derived_source_end: date,
        manifest_path: str | Path,
        started_at: datetime | None = None,
    ) -> int:
        if derived_source_start > derived_source_end:
            raise ValueError("derived source start must not be after end")
        timestamp = _now_iso() if started_at is None else to_nem_iso(started_at)
        with self.connection() as connection, connection:
            cursor = connection.execute(
                """
                INSERT INTO build_run (
                    delivery_date, region_id, started_at, status,
                    derived_source_start, derived_source_end, manifest_path, database_path
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    delivery_date.isoformat(),
                    region_id,
                    timestamp,
                    BuildStatus.RUNNING.value,
                    derived_source_start.isoformat(),
                    derived_source_end.isoformat(),
                    str(Path(manifest_path).expanduser().resolve()),
                    str(self.database_path),
                ),
            )
            return int(cursor.lastrowid)

    begin_build = start_build

    def finish_build(
        self,
        build_run_id: int,
        result: BuildResult,
        *,
        finished_at: datetime | None = None,
    ) -> None:
        if result.status is not BuildStatus.SUCCESS:
            raise ValueError("finish_build requires a successful BuildResult")
        timestamp = _now_iso() if finished_at is None else to_nem_iso(finished_at)
        with self.connection() as connection, connection:
            current = connection.execute(
                """
                SELECT delivery_date, region_id, status, derived_source_start,
                       derived_source_end, manifest_path, database_path
                FROM build_run WHERE build_run_id = ?
                """,
                (build_run_id,),
            ).fetchone()
            if current is None:
                raise RecordNotFoundError(f"build run {build_run_id} does not exist")
            if current["status"] != BuildStatus.RUNNING.value:
                raise StorageConflictError(
                    f"build run {build_run_id} is already {current['status']}"
                )
            if (
                current["delivery_date"] != result.delivery_date.isoformat()
                or current["region_id"] != result.region_id
                or current["derived_source_start"] != result.derived_source_start.isoformat()
                or current["derived_source_end"] != result.derived_source_end.isoformat()
                or Path(current["manifest_path"]) != result.manifest_path.expanduser().resolve()
                or Path(current["database_path"]) != result.database_path.expanduser().resolve()
                or result.database_path.expanduser().resolve() != self.database_path
            ):
                raise StorageConflictError("BuildResult does not identify the open build run")
            connection.execute(
                """
                UPDATE build_run
                SET finished_at = ?, status = ?, derived_source_start = ?,
                    derived_source_end = ?, manifest_path = ?, database_path = ?,
                    source_file_count = ?, source_member_count = ?, source_record_count = ?,
                    target_count = ?, p5_vintage_count = ?, p30_vintage_count = ?,
                    native_point_count = ?, as_of_state_count = ?,
                    composite_available_count = ?, warning_count = ?, rejection_count = ?,
                    fusion_failure_count = ?, summary = ?
                WHERE build_run_id = ?
                """,
                (
                    timestamp,
                    BuildStatus.SUCCESS.value,
                    result.derived_source_start.isoformat(),
                    result.derived_source_end.isoformat(),
                    str(result.manifest_path.expanduser().resolve()),
                    str(result.database_path.expanduser().resolve()),
                    result.source_file_count,
                    result.source_member_count,
                    result.source_record_count,
                    result.target_count,
                    result.p5_vintage_count,
                    result.p30_vintage_count,
                    result.native_point_count,
                    result.as_of_state_count,
                    result.composite_available_count,
                    result.warning_count,
                    result.rejection_count,
                    result.fusion_failure_count,
                    result.summary,
                    build_run_id,
                ),
            )

    def fail_build(
        self,
        build_run_id: int,
        summary: str,
        *,
        warning_count: int = 0,
        rejection_count: int = 0,
        fusion_failure_count: int = 0,
        manifest_path: str | Path | None = None,
        finished_at: datetime | None = None,
    ) -> None:
        if min(warning_count, rejection_count, fusion_failure_count) < 0:
            raise ValueError("build counts cannot be negative")
        timestamp = _now_iso() if finished_at is None else to_nem_iso(finished_at)
        resolved_manifest = (
            None if manifest_path is None else str(Path(manifest_path).expanduser().resolve())
        )
        with self.connection() as connection, connection:
            cursor = connection.execute(
                """
                UPDATE build_run
                SET finished_at = ?, status = ?, warning_count = ?, rejection_count = ?,
                    fusion_failure_count = ?, summary = ?,
                    manifest_path = COALESCE(?, manifest_path)
                WHERE build_run_id = ? AND status = ?
                """,
                (
                    timestamp,
                    BuildStatus.FAILED.value,
                    warning_count,
                    rejection_count,
                    fusion_failure_count,
                    summary,
                    resolved_manifest,
                    build_run_id,
                    BuildStatus.RUNNING.value,
                ),
            )
            if cursor.rowcount != 1:
                raise StorageConflictError(
                    f"build run {build_run_id} is missing or no longer running"
                )

    mark_build_failed = fail_build

    def get_build_run(self, build_run_id: int) -> BuildRunRecord:
        with self.connection(read_only=True) as connection:
            row = connection.execute(
                "SELECT * FROM build_run WHERE build_run_id = ?", (build_run_id,)
            ).fetchone()
        if row is None:
            raise RecordNotFoundError(f"build run {build_run_id} does not exist")
        return self._build_run_from_row(row)

    def available_delivery_days(self, *, region_id: str = "NSW1") -> tuple[date, ...]:
        """Return successful days whose database and manifest still reconcile."""
        with self.connection(read_only=True) as connection:
            rows = connection.execute(
                """
                SELECT * FROM build_run
                WHERE status = ? AND region_id = ?
                ORDER BY delivery_date, finished_at DESC, build_run_id DESC
                """,
                (BuildStatus.SUCCESS.value, region_id),
            ).fetchall()
        found: list[date] = []
        seen: set[str] = set()
        database_validity: dict[Path, bool] = {}
        manifest_validity: dict[tuple[Path, int], bool] = {}
        for row in rows:
            day = str(row["delivery_date"])
            if day in seen:
                continue
            database_path = Path(row["database_path"])
            manifest_path = Path(row["manifest_path"])
            if database_path not in database_validity:
                database_validity[database_path] = self._is_valid_database(database_path)
            manifest_key = (manifest_path, int(row["build_run_id"]))
            if manifest_key not in manifest_validity:
                manifest_validity[manifest_key] = self._is_valid_manifest(
                    manifest_path,
                    build_row=row,
                )
            database_is_valid = database_validity[database_path]
            manifest_is_valid = manifest_validity[manifest_key]
            if database_is_valid and manifest_is_valid:
                found.append(date.fromisoformat(day))
                seen.add(day)
        return tuple(found)

    list_available_days = available_delivery_days

    @staticmethod
    def _is_valid_database(path: Path) -> bool:
        if not path.is_file():
            return False
        try:
            connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
            try:
                version = connection.execute(
                    "SELECT meta_value FROM schema_meta WHERE meta_key = ?",
                    ("schema_version",),
                ).fetchone()
                quick_check = connection.execute("PRAGMA quick_check").fetchone()
            finally:
                connection.close()
        except sqlite3.Error:
            return False
        return version == (SCHEMA_VERSION,) and quick_check == ("ok",)

    @staticmethod
    def _is_valid_manifest(path: Path, *, build_row: sqlite3.Row) -> bool:
        """Validate a successful manifest against its authoritative build row."""
        if not path.is_file():
            return False
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return False
        if not isinstance(payload, dict):
            return False
        result = payload.get("build_result")
        coverage = payload.get("candidate_source_coverage")
        integrity = payload.get("database_integrity")
        if not isinstance(result, dict) or not isinstance(coverage, dict):
            return False
        if not isinstance(integrity, dict):
            return False
        duplicate_counts = integrity.get("duplicate_counts")
        orphan_counts = integrity.get("orphan_counts")
        if not isinstance(duplicate_counts, dict) or not duplicate_counts:
            return False
        if not isinstance(orphan_counts, dict) or not orphan_counts:
            return False
        try:
            manifest_path = Path(str(result["manifest_path"])).expanduser().resolve()
            database_path = Path(str(result["database_path"])).expanduser().resolve()
        except (KeyError, OSError, RuntimeError, ValueError):
            return False
        expected_result: dict[str, object] = {
            "delivery_date": str(build_row["delivery_date"]),
            "region_id": str(build_row["region_id"]),
            "derived_source_start": str(build_row["derived_source_start"]),
            "derived_source_end": str(build_row["derived_source_end"]),
            "source_file_count": int(build_row["source_file_count"]),
            "source_member_count": int(build_row["source_member_count"]),
            "source_record_count": int(build_row["source_record_count"]),
            "target_count": int(build_row["target_count"]),
            "p5_vintage_count": int(build_row["p5_vintage_count"]),
            "p30_vintage_count": int(build_row["p30_vintage_count"]),
            "native_point_count": int(build_row["native_point_count"]),
            "as_of_state_count": int(build_row["as_of_state_count"]),
            "composite_available_count": int(build_row["composite_available_count"]),
            "fusion_failure_count": int(build_row["fusion_failure_count"]),
            "warning_count": int(build_row["warning_count"]),
            "rejection_count": int(build_row["rejection_count"]),
            "status": BuildStatus.SUCCESS.value,
            "summary": str(build_row["summary"]),
        }
        result_matches = all(result.get(key) == value for key, value in expected_result.items())
        coverage_matches = (
            coverage.get("source_start") == build_row["derived_source_start"]
            and coverage.get("source_end") == build_row["derived_source_end"]
        )
        integrity_ok = (
            integrity.get("integrity_messages") == ["ok"]
            and integrity.get("foreign_keys_enabled") is True
            and integrity.get("foreign_key_violations") == []
            and not any(duplicate_counts.values())
            and not any(orphan_counts.values())
            and integrity.get("missing_indexes") == []
        )
        return (
            payload.get("manifest_schema_version") == MANIFEST_SCHEMA_VERSION
            # This value records the schema used when the immutable manifest
            # was written. Current-database validity is checked independently
            # by _is_valid_database, so a migrated v1 build remains visible.
            and payload.get("database_schema_version")
            in SUPPORTED_MANIFEST_DATABASE_SCHEMA_VERSIONS
            and payload.get("requested_delivery_day") == build_row["delivery_date"]
            and payload.get("region") == build_row["region_id"]
            and payload.get("build_status") == BuildStatus.SUCCESS.value
            and manifest_path == path.expanduser().resolve()
            and database_path == Path(build_row["database_path"]).expanduser().resolve()
            and result_matches
            and coverage_matches
            and integrity_ok
        )

    @staticmethod
    def _build_run_from_row(row: sqlite3.Row) -> BuildRunRecord:
        return BuildRunRecord(
            build_run_id=int(row["build_run_id"]),
            delivery_date=date.fromisoformat(row["delivery_date"]),
            region_id=str(row["region_id"]),
            started_at=parse_nem_datetime(row["started_at"]),
            finished_at=_parse_optional_datetime(row["finished_at"]),
            status=BuildStatus(row["status"]),
            derived_source_start=date.fromisoformat(row["derived_source_start"]),
            derived_source_end=date.fromisoformat(row["derived_source_end"]),
            manifest_path=Path(row["manifest_path"]),
            database_path=Path(row["database_path"]),
            source_file_count=int(row["source_file_count"]),
            source_member_count=int(row["source_member_count"]),
            source_record_count=int(row["source_record_count"]),
            target_count=int(row["target_count"]),
            p5_vintage_count=int(row["p5_vintage_count"]),
            p30_vintage_count=int(row["p30_vintage_count"]),
            native_point_count=int(row["native_point_count"]),
            as_of_state_count=int(row["as_of_state_count"]),
            composite_available_count=int(row["composite_available_count"]),
            warning_count=int(row["warning_count"]),
            rejection_count=int(row["rejection_count"]),
            fusion_failure_count=int(row["fusion_failure_count"]),
            summary=str(row["summary"]),
        )

    def upsert_source_file(
        self,
        member: SourceMember,
        *,
        parser_version: str,
        content_length: int | None = None,
    ) -> int:
        """Record one safe archive member, rejecting changed bytes at an existing URL."""
        artifact = member.artifact
        if not parser_version:
            raise ValueError("parser_version must not be blank")
        if artifact.sha256 is None:
            raise ValueError("source artifact must have a SHA-256 before storage")
        checksum = artifact.sha256.lower()
        if len(checksum) != 64 or any(
            character not in "0123456789abcdef" for character in checksum
        ):
            raise ValueError("source artifact SHA-256 must be 64 hexadecimal characters")
        if artifact.retrieved_at is None:
            raise ValueError("source artifact must retain its retrieval timestamp")
        if (artifact.historical_available_at is None) != (artifact.availability_basis is None):
            raise ValueError("historical availability and its basis must be supplied together")
        values: dict[str, object] = {
            "url": artifact.url,
            "local_path": str(artifact.local_path.expanduser().resolve()),
            "archive_name": artifact.archive_name,
            "member_name": member.member_name,
            "product": artifact.product.value,
            "source_table": member.source_table,
            "table_version": member.table_version,
            "content_length": artifact.size if content_length is None else content_length,
            "size_bytes": artifact.size,
            "sha256": checksum,
            "historical_available_at": _optional_iso(artifact.historical_available_at),
            "availability_basis": (
                None if artifact.availability_basis is None else artifact.availability_basis.value
            ),
            "retrieved_at": to_nem_iso(artifact.retrieved_at),
            "parser_version": parser_version,
            "row_count": member.row_count,
        }
        with self.connection() as connection, connection:
            existing = connection.execute(
                "SELECT * FROM source_file WHERE url = ? AND member_name = ?",
                (artifact.url, member.member_name),
            ).fetchone()
            if existing is not None:
                if existing["sha256"] != checksum:
                    raise StorageConflictError(
                        "official source content changed at retained URL/member: "
                        f"{artifact.url} :: {member.member_name}"
                    )
                immutable_keys = (
                    "archive_name",
                    "product",
                    "source_table",
                    "table_version",
                    "content_length",
                    "size_bytes",
                    "historical_available_at",
                    "availability_basis",
                    "row_count",
                )
                if not _row_matches(existing, {key: values[key] for key in immutable_keys}):
                    raise StorageConflictError(
                        "source member metadata conflicts for "
                        f"{artifact.url} :: {member.member_name}"
                    )
                return int(existing["source_id"])
            columns = ", ".join(values)
            placeholders = ", ".join("?" for _ in values)
            cursor = connection.execute(
                f"INSERT INTO source_file ({columns}) VALUES ({placeholders})",
                tuple(values.values()),
            )
            return int(cursor.lastrowid)

    put_source_member = upsert_source_file

    def get_source_file(self, source_id: int) -> StoredSourceFile:
        with self.connection(read_only=True) as connection:
            row = connection.execute(
                "SELECT * FROM source_file WHERE source_id = ?", (source_id,)
            ).fetchone()
        if row is None:
            raise RecordNotFoundError(f"source file {source_id} does not exist")
        return StoredSourceFile(
            source_id=int(row["source_id"]),
            url=str(row["url"]),
            local_path=Path(row["local_path"]),
            archive_name=str(row["archive_name"]),
            member_name=str(row["member_name"]),
            product=Product(row["product"]),
            source_table=str(row["source_table"]),
            table_version=None if row["table_version"] is None else int(row["table_version"]),
            content_length=(None if row["content_length"] is None else int(row["content_length"])),
            size_bytes=None if row["size_bytes"] is None else int(row["size_bytes"]),
            sha256=str(row["sha256"]),
            historical_available_at=_parse_optional_datetime(row["historical_available_at"]),
            availability_basis=(
                None
                if row["availability_basis"] is None
                else AvailabilityBasis(row["availability_basis"])
            ),
            retrieved_at=parse_nem_datetime(row["retrieved_at"]),
            parser_version=str(row["parser_version"]),
            row_count=int(row["row_count"]),
        )

    def link_source_to_build(self, build_run_id: int, source_id: int) -> None:
        with self.connection() as connection, connection:
            connection.execute(
                """
                INSERT INTO build_source_file (build_run_id, source_id)
                VALUES (?, ?)
                ON CONFLICT (build_run_id, source_id) DO NOTHING
                """,
                (build_run_id, source_id),
            )

    def upsert_scenario_offset(self, offset: ScenarioOffset) -> int:
        if offset.source_id is None:
            raise ValueError("scenario mapping provenance requires source_id")
        values: dict[str, object] = {
            "product": offset.product.value,
            "effective_version": offset.effective_version,
            "effective_from": _optional_iso(offset.effective_from),
            "effective_to": _optional_iso(offset.effective_to),
            "scenario_id": offset.scenario_id,
            "region_id": offset.region_id,
            "delta_mw": _require_finite(offset.delta_mw, name="scenario delta"),
            "source_id": offset.source_id,
            "source_member": offset.source_member,
            "source_row": offset.source_row,
        }
        with self.connection() as connection, connection:
            source = connection.execute(
                "SELECT product, member_name FROM source_file WHERE source_id = ?",
                (offset.source_id,),
            ).fetchone()
            if source is None:
                raise RecordNotFoundError(f"source file {offset.source_id} does not exist")
            if (
                source["product"] != offset.product.value
                or source["member_name"] != offset.source_member
            ):
                raise StorageConflictError(
                    "scenario mapping provenance does not match its source member"
                )
            existing = connection.execute(
                """
                SELECT * FROM scenario_offset
                WHERE product = ? AND effective_version = ?
                  AND scenario_id = ? AND region_id = ?
                """,
                (
                    offset.product.value,
                    offset.effective_version,
                    offset.scenario_id,
                    offset.region_id,
                ),
            ).fetchone()
            if existing is not None:
                natural_key = {"product", "effective_version", "scenario_id", "region_id"}
                compare = {key: value for key, value in values.items() if key not in natural_key}
                if not _row_matches(existing, compare):
                    raise StorageConflictError(
                        "conflicting effective scenario mapping for "
                        f"{offset.product}/{offset.effective_version}/{offset.scenario_id}/"
                        f"{offset.region_id}"
                    )
                return int(existing["scenario_offset_id"])
            columns = ", ".join(values)
            placeholders = ", ".join("?" for _ in values)
            cursor = connection.execute(
                f"INSERT INTO scenario_offset ({columns}) VALUES ({placeholders})",
                tuple(values.values()),
            )
            return int(cursor.lastrowid)

    def load_scenario_offsets(
        self, product: Product, effective_version: str
    ) -> tuple[ScenarioOffset, ...]:
        with self.connection(read_only=True) as connection:
            rows = connection.execute(
                """
                SELECT * FROM scenario_offset
                WHERE product = ? AND effective_version = ?
                ORDER BY scenario_id, region_id
                """,
                (product.value, effective_version),
            ).fetchall()
        return tuple(
            ScenarioOffset(
                product=Product(row["product"]),
                effective_version=str(row["effective_version"]),
                effective_from=_parse_optional_datetime(row["effective_from"]),
                effective_to=_parse_optional_datetime(row["effective_to"]),
                scenario_id=str(row["scenario_id"]),
                region_id=str(row["region_id"]),
                delta_mw=float(row["delta_mw"]),
                source_id=int(row["source_id"]),
                source_member=str(row["source_member"]),
                source_row=int(row["source_row"]),
            )
            for row in rows
        )

    def upsert_native_curve(self, curve: NativeCurve) -> int:
        """Insert one immutable native vintage and its points idempotently."""
        with self.connection() as connection, connection:
            return self._upsert_native_curve(connection, curve)

    def upsert_native_curves(self, curves: Iterable[NativeCurve]) -> tuple[int, ...]:
        """Insert many complete vintages in one transaction."""
        with self.connection() as connection, connection:
            return tuple(self._upsert_native_curve(connection, curve) for curve in curves)

    def _upsert_native_curve(self, connection: sqlite3.Connection, curve: NativeCurve) -> int:
        target = to_nem_iso(curve.target_datetime)
        run_timestamp = to_nem_iso(curve.run_timestamp)
        available_at = to_nem_iso(curve.available_at)
        expected_origin = (
            PointOrigin.P5_DIRECT if curve.product is Product.P5 else PointOrigin.P30_DIRECT
        )
        if any(point.origin is not expected_origin for point in curve.points):
            raise ValueError(f"native {curve.product} curve contains an invalid point origin")
        values: dict[str, object] = {
            "product": curve.product.value,
            "run_id": curve.run_id,
            "run_timestamp": run_timestamp,
            "available_at": available_at,
            "availability_basis": curve.availability_basis.value,
            "target_datetime": target,
            "region_id": curve.region_id,
            "intervention": curve.intervention,
            "base_requirement_mw": curve.base_requirement_mw,
            "base_rrp_per_mwh": curve.base_rrp_per_mwh,
            "quality_status": curve.quality_status.value,
            "unavailable_reason": curve.unavailable_reason,
            "timing_warning": curve.timing_warning,
            "base_source_id": curve.base_source_id,
            "sensitivity_source_id": curve.sensitivity_source_id,
        }
        existing = connection.execute(
            """
            SELECT * FROM curve_vintage
            WHERE product = ? AND run_id = ? AND run_timestamp = ?
              AND target_datetime = ? AND region_id = ? AND intervention = ?
            """,
            (
                curve.product.value,
                curve.run_id,
                run_timestamp,
                target,
                curve.region_id,
                curve.intervention,
            ),
        ).fetchone()
        if existing is None:
            columns = ", ".join(values)
            placeholders = ", ".join("?" for _ in values)
            cursor = connection.execute(
                f"INSERT INTO curve_vintage ({columns}) VALUES ({placeholders})",
                tuple(values.values()),
            )
            vintage_id = int(cursor.lastrowid)
        else:
            if not _row_matches(existing, values):
                raise StorageConflictError(
                    "conflicting native vintage for natural key "
                    f"{curve.product}/{curve.run_id}/{target}/{curve.region_id}/"
                    f"{curve.intervention}"
                )
            vintage_id = int(existing["vintage_id"])
        self._upsert_native_points(connection, vintage_id, curve.points)
        return vintage_id

    @staticmethod
    def _upsert_native_points(
        connection: sqlite3.Connection,
        vintage_id: int,
        points: tuple[NativeCurvePoint, ...],
    ) -> None:
        incoming_keys = {point.source_point_key for point in points}
        if len(incoming_keys) != len(points):
            raise StorageConflictError("native curve contains duplicate source point keys")
        stored_rows = connection.execute(
            "SELECT * FROM curve_point WHERE vintage_id = ?", (vintage_id,)
        ).fetchall()
        stored_keys = {str(row["source_point_key"]) for row in stored_rows}
        if stored_rows and stored_keys != incoming_keys:
            raise StorageConflictError("immutable native vintage already contains different points")
        product = connection.execute(
            "SELECT product FROM curve_vintage WHERE vintage_id = ?", (vintage_id,)
        ).fetchone()["product"]
        source_ids = {point.source_id for point in points if point.source_id is not None}
        source_members: dict[int, tuple[str, str]] = {}
        if source_ids:
            placeholders = ", ".join("?" for _ in source_ids)
            sources = connection.execute(
                f"""
                SELECT source_id, product, member_name FROM source_file
                WHERE source_id IN ({placeholders})
                """,
                tuple(sorted(source_ids)),
            ).fetchall()
            source_members = {
                int(row["source_id"]): (str(row["product"]), str(row["member_name"]))
                for row in sources
            }
            if set(source_members) != source_ids:
                raise RecordNotFoundError("one or more native point source files do not exist")
        for point in points:
            if point.source_id is not None and source_members[point.source_id] != (
                product,
                point.source_member,
            ):
                raise StorageConflictError(
                    f"native point provenance does not match source {point.source_id}"
                )
            values: dict[str, object] = {
                "vintage_id": vintage_id,
                "scenario_id": point.scenario_id,
                "delta_mw": _require_finite(point.shock_mw, name="native shock"),
                "absolute_requirement_mw": _require_finite(
                    point.absolute_requirement_mw, name="native requirement"
                ),
                "scenario_rrp_per_mwh": _require_finite(point.price_per_mwh, name="native price"),
                "relative_price_per_mwh": _require_finite(
                    point.relative_price_per_mwh, name="native relative price"
                ),
                "is_base": int(point.is_base),
                "point_origin": point.origin.value,
                "quality_status": point.quality_status.value,
                "source_id": point.source_id,
                "source_member": point.source_member,
                "source_row": point.source_row,
                "source_column": point.source_column,
                "source_point_key": point.source_point_key,
            }
            existing = connection.execute(
                "SELECT * FROM curve_point WHERE source_point_key = ?",
                (point.source_point_key,),
            ).fetchone()
            if existing is not None:
                if not _row_matches(existing, values):
                    raise StorageConflictError(f"conflicting native point {point.source_point_key}")
                continue
            columns = ", ".join(values)
            placeholders = ", ".join("?" for _ in values)
            connection.execute(
                f"INSERT INTO curve_point ({columns}) VALUES ({placeholders})",
                tuple(values.values()),
            )

    def load_native_curve(self, vintage_id: int) -> NativeCurve:
        with self.connection(read_only=True) as connection:
            return self._load_native_curve(connection, vintage_id)

    def load_native_curves(self, vintage_ids: Iterable[int]) -> tuple[NativeCurve, ...]:
        """Load many immutable curves through one read-only connection."""
        identifiers = tuple(vintage_ids)
        with self.connection(read_only=True) as connection:
            return tuple(
                self._load_native_curve(connection, vintage_id) for vintage_id in identifiers
            )

    def _load_native_curve(self, connection: sqlite3.Connection, vintage_id: int) -> NativeCurve:
        vintage = connection.execute(
            "SELECT * FROM curve_vintage WHERE vintage_id = ?", (vintage_id,)
        ).fetchone()
        if vintage is None:
            raise RecordNotFoundError(f"native vintage {vintage_id} does not exist")
        point_rows = connection.execute(
            """
            SELECT * FROM curve_point
            WHERE vintage_id = ?
            ORDER BY delta_mw, curve_point_id
            """,
            (vintage_id,),
        ).fetchall()
        points = tuple(self._native_point_from_row(row) for row in point_rows)
        return NativeCurve(
            vintage_id=int(vintage["vintage_id"]),
            product=Product(vintage["product"]),
            target_datetime=parse_nem_datetime(vintage["target_datetime"]),
            available_at=parse_nem_datetime(vintage["available_at"]),
            availability_basis=AvailabilityBasis(vintage["availability_basis"]),
            run_id=str(vintage["run_id"]),
            run_timestamp=parse_nem_datetime(vintage["run_timestamp"]),
            region_id=str(vintage["region_id"]),
            intervention=int(vintage["intervention"]),
            base_requirement_mw=(
                None
                if vintage["base_requirement_mw"] is None
                else float(vintage["base_requirement_mw"])
            ),
            base_rrp_per_mwh=(
                None if vintage["base_rrp_per_mwh"] is None else float(vintage["base_rrp_per_mwh"])
            ),
            points=points,
            quality_status=CurveQualityStatus(vintage["quality_status"]),
            unavailable_reason=vintage["unavailable_reason"],
            base_source_id=vintage["base_source_id"],
            sensitivity_source_id=vintage["sensitivity_source_id"],
            timing_warning=vintage["timing_warning"],
        )

    @staticmethod
    def _native_point_from_row(row: sqlite3.Row) -> NativeCurvePoint:
        return NativeCurvePoint(
            point_id=int(row["curve_point_id"]),
            vintage_id=int(row["vintage_id"]),
            scenario_id=row["scenario_id"],
            shock_mw=float(row["delta_mw"]),
            absolute_requirement_mw=float(row["absolute_requirement_mw"]),
            price_per_mwh=float(row["scenario_rrp_per_mwh"]),
            relative_price_per_mwh=float(row["relative_price_per_mwh"]),
            is_base=bool(row["is_base"]),
            origin=PointOrigin(row["point_origin"]),
            quality_status=CurveQualityStatus(row["quality_status"]),
            source_id=row["source_id"],
            source_member=str(row["source_member"]),
            source_row=int(row["source_row"]),
            source_column=str(row["source_column"]),
            source_point_key=str(row["source_point_key"]),
        )

    def select_latest_eligible_vintage(
        self,
        *,
        product: Product,
        target_datetime: datetime,
        as_of_datetime: datetime,
        region_id: str = "NSW1",
    ) -> int | None:
        """Select strictly by ``available_at < as_of < target``."""
        target = ensure_nem_datetime(target_datetime, name="target")
        as_of = ensure_nem_datetime(as_of_datetime, name="as_of")
        if as_of >= target:
            raise ValueError("as-of must be strictly before target")
        with self.connection(read_only=True) as connection:
            rows = connection.execute(
                """
                SELECT vintage_id, available_at
                FROM curve_vintage
                WHERE product = ? AND target_datetime = ? AND region_id = ?
                  AND intervention = 0 AND available_at < ? AND available_at < ?
                ORDER BY available_at DESC, vintage_id
                LIMIT 2
                """,
                (
                    product.value,
                    to_nem_iso(target),
                    region_id,
                    to_nem_iso(as_of),
                    to_nem_iso(target),
                ),
            ).fetchall()
        if not rows:
            return None
        if len(rows) > 1 and rows[0]["available_at"] == rows[1]["available_at"]:
            raise AmbiguousSourceSelectionError(
                f"multiple {product} vintages tie at {rows[0]['available_at']} for "
                f"{target.isoformat()}"
            )
        return int(rows[0]["vintage_id"])

    def upsert_asof_state(
        self,
        *,
        target_datetime: datetime,
        as_of_datetime: datetime,
        latest_p5_vintage_id: int | None,
        latest_p30_vintage_id: int | None,
        native_target_compatible: bool | None = None,
        availability_status: CurveAvailabilityStatus = CurveAvailabilityStatus.AVAILABLE,
        region_id: str = "NSW1",
    ) -> int:
        compatible = (
            is_native_p30_target(target_datetime)
            if native_target_compatible is None
            else native_target_compatible
        )
        state = AsofStateWrite(
            target_datetime=target_datetime,
            as_of_datetime=as_of_datetime,
            latest_p5_vintage_id=latest_p5_vintage_id,
            latest_p30_vintage_id=latest_p30_vintage_id,
            native_target_compatible=compatible,
            availability_status=availability_status,
            region_id=region_id,
        )
        with self.connection() as connection, connection:
            return self._upsert_asof_state(connection, state)

    def upsert_asof_states(self, states: Iterable[AsofStateWrite]) -> tuple[int, ...]:
        """Write explicit decision states transactionally without copying native points."""
        with self.connection() as connection, connection:
            return tuple(self._upsert_asof_state(connection, state) for state in states)

    def _upsert_asof_state(self, connection: sqlite3.Connection, state: AsofStateWrite) -> int:
        target_datetime = state.target_datetime
        as_of_datetime = state.as_of_datetime
        latest_p5_vintage_id = state.latest_p5_vintage_id
        latest_p30_vintage_id = state.latest_p30_vintage_id
        compatible = state.native_target_compatible
        availability_status = state.availability_status
        region_id = state.region_id
        target = ensure_nem_datetime(target_datetime, name="target")
        as_of = ensure_nem_datetime(as_of_datetime, name="as_of")
        if as_of >= target:
            raise ValueError("as-of must be strictly before target")
        actual_compatibility = is_native_p30_target(target)
        if compatible != actual_compatibility:
            raise ValueError("native-target compatibility does not match the exact target")
        if latest_p30_vintage_id is not None and not compatible:
            raise ValueError("a non-half-hour target cannot reference a P30 vintage")
        target_text = to_nem_iso(target)
        as_of_text = to_nem_iso(as_of)
        self._validate_asof_reference(
            connection,
            latest_p5_vintage_id,
            expected_product=Product.P5,
            target=target_text,
            as_of=as_of_text,
            region_id=region_id,
        )
        self._validate_asof_reference(
            connection,
            latest_p30_vintage_id,
            expected_product=Product.P30,
            target=target_text,
            as_of=as_of_text,
            region_id=region_id,
        )
        existing = connection.execute(
            """
            SELECT * FROM asof_state
            WHERE region_id = ? AND target_datetime = ? AND as_of_datetime = ?
            """,
            (region_id, target_text, as_of_text),
        ).fetchone()
        values = (
            latest_p5_vintage_id,
            latest_p30_vintage_id,
            int(compatible),
            availability_status.value,
        )
        if existing is None:
            cursor = connection.execute(
                """
                INSERT INTO asof_state (
                    region_id, target_datetime, as_of_datetime,
                    latest_p5_vintage_id, latest_p30_vintage_id,
                    native_target_compatible, availability_status
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (region_id, target_text, as_of_text, *values),
            )
            return int(cursor.lastrowid)
        state_id = int(existing["asof_state_id"])
        current = (
            existing["latest_p5_vintage_id"],
            existing["latest_p30_vintage_id"],
            existing["native_target_compatible"],
            existing["availability_status"],
        )
        if current != values:
            connection.execute("DELETE FROM derived_curve WHERE asof_state_id = ?", (state_id,))
            connection.execute(
                """
                UPDATE asof_state
                SET latest_p5_vintage_id = ?, latest_p30_vintage_id = ?,
                    native_target_compatible = ?, availability_status = ?
                WHERE asof_state_id = ?
                """,
                (*values, state_id),
            )
        return state_id

    @staticmethod
    def _validate_asof_reference(
        connection: sqlite3.Connection,
        vintage_id: int | None,
        *,
        expected_product: Product,
        target: str,
        as_of: str,
        region_id: str,
    ) -> None:
        if vintage_id is None:
            return
        row = connection.execute(
            """
            SELECT product, target_datetime, region_id, intervention, available_at
            FROM curve_vintage WHERE vintage_id = ?
            """,
            (vintage_id,),
        ).fetchone()
        if row is None:
            raise RecordNotFoundError(f"native vintage {vintage_id} does not exist")
        if (
            row["product"] != expected_product.value
            or row["target_datetime"] != target
            or row["region_id"] != region_id
            or row["intervention"] != 0
        ):
            raise StorageConflictError(
                f"vintage {vintage_id} does not align with {expected_product} as-of state"
            )
        if not (row["available_at"] < as_of and row["available_at"] < target):
            raise StorageConflictError(
                f"vintage {vintage_id} violates available_at < as_of < target"
            )

    def get_asof_state(
        self,
        target_datetime: datetime,
        as_of_datetime: datetime,
        *,
        region_id: str = "NSW1",
    ) -> AsofStateRecord | None:
        with self.connection(read_only=True) as connection:
            row = connection.execute(
                """
                SELECT * FROM asof_state
                WHERE region_id = ? AND target_datetime = ? AND as_of_datetime = ?
                """,
                (region_id, to_nem_iso(target_datetime), to_nem_iso(as_of_datetime)),
            ).fetchone()
        return None if row is None else self._asof_from_row(row)

    def asof_states_for_target(
        self, target_datetime: datetime, *, region_id: str = "NSW1"
    ) -> tuple[AsofStateRecord, ...]:
        with self.connection(read_only=True) as connection:
            rows = connection.execute(
                """
                SELECT * FROM asof_state
                WHERE region_id = ? AND target_datetime = ?
                ORDER BY as_of_datetime
                """,
                (region_id, to_nem_iso(target_datetime)),
            ).fetchall()
        return tuple(self._asof_from_row(row) for row in rows)

    def load_target_plot_history(
        self,
        target_datetime: datetime,
        *,
        method_version: str,
        region_id: str = "NSW1",
    ) -> TargetPlotHistory:
        """Load bounded display history for one exact target in three indexed selects.

        Native points are reached only through distinct vintage IDs referenced by
        that target's persisted as-of states. Derived points are limited to the
        requested method and successful composite rows for the same target. This
        display query does not participate in source selection.
        """
        target = ensure_nem_datetime(target_datetime, name="target")
        target_text = to_nem_iso(target)
        with self.connection(read_only=True) as connection:
            state_rows = connection.execute(
                """
                SELECT latest_p5_vintage_id, latest_p30_vintage_id
                FROM asof_state
                WHERE region_id = ? AND target_datetime = ?
                  AND as_of_datetime < ?
                ORDER BY as_of_datetime
                """,
                (region_id, target_text, target_text),
            ).fetchall()
            p5_ids = tuple(
                sorted(
                    {
                        int(row["latest_p5_vintage_id"])
                        for row in state_rows
                        if row["latest_p5_vintage_id"] is not None
                    }
                )
            )
            p30_ids = tuple(
                sorted(
                    {
                        int(row["latest_p30_vintage_id"])
                        for row in state_rows
                        if row["latest_p30_vintage_id"] is not None
                    }
                )
            )
            vintage_ids = (*p5_ids, *p30_ids)
            if vintage_ids:
                placeholders = ", ".join("?" for _ in vintage_ids)
                native_rows = connection.execute(
                    f"""
                    SELECT cv.product, cp.absolute_requirement_mw,
                           cp.scenario_rrp_per_mwh, cp.delta_mw,
                           cp.relative_price_per_mwh
                    FROM curve_vintage AS cv
                    JOIN curve_point AS cp ON cp.vintage_id = cv.vintage_id
                    WHERE cv.vintage_id IN ({placeholders})
                      AND cv.region_id = ? AND cv.target_datetime = ?
                      AND cv.intervention = 0 AND cv.available_at < ?
                    ORDER BY cv.product, cv.vintage_id, cp.delta_mw
                    """,
                    (*vintage_ids, region_id, target_text, target_text),
                ).fetchall()
            else:
                native_rows = connection.execute(
                    """
                    SELECT cv.product, cp.absolute_requirement_mw,
                           cp.scenario_rrp_per_mwh, cp.delta_mw,
                           cp.relative_price_per_mwh
                    FROM curve_vintage AS cv
                    JOIN curve_point AS cp ON cp.vintage_id = cv.vintage_id
                    WHERE 0
                    """
                ).fetchall()
            derived_rows = connection.execute(
                """
                SELECT dc.derived_curve_id, dp.derived_point_id,
                       dp.absolute_requirement_mw, dp.absolute_price_per_mwh,
                       dp.shock_mw, dp.relative_price_per_mwh
                FROM asof_state AS state
                JOIN derived_curve AS dc
                  ON dc.asof_state_id = state.asof_state_id
                JOIN curve_vintage AS p5
                  ON p5.vintage_id = dc.source_p5_vintage_id
                JOIN curve_vintage AS p30
                  ON p30.vintage_id = dc.source_p30_vintage_id
                LEFT JOIN derived_point AS dp
                  ON dp.derived_curve_id = dc.derived_curve_id
                WHERE state.region_id = ? AND state.target_datetime = ?
                  AND state.as_of_datetime < ?
                  AND dc.method_version = ?
                  AND dc.fusion_status = ?
                  AND dc.source_p5_vintage_id = state.latest_p5_vintage_id
                  AND dc.source_p30_vintage_id = state.latest_p30_vintage_id
                  AND p5.product = ? AND p30.product = ?
                  AND p5.region_id = state.region_id
                  AND p30.region_id = state.region_id
                  AND p5.target_datetime = state.target_datetime
                  AND p30.target_datetime = state.target_datetime
                  AND p5.intervention = 0 AND p30.intervention = 0
                  AND p5.available_at < state.as_of_datetime
                  AND p30.available_at < state.as_of_datetime
                  AND p5.available_at < state.target_datetime
                  AND p30.available_at < state.target_datetime
                ORDER BY dc.derived_curve_id, dp.ordinal
                """,
                (
                    region_id,
                    target_text,
                    target_text,
                    method_version,
                    FusionStatus.COMPOSITE_AVAILABLE_UNCALIBRATED.value,
                    Product.P5.value,
                    Product.P30.value,
                ),
            ).fetchall()

        native_points = tuple(
            TargetPlotPointRecord(
                product=Product(row["product"]),
                absolute_requirement_mw=float(row["absolute_requirement_mw"]),
                absolute_price_per_mwh=float(row["scenario_rrp_per_mwh"]),
                shock_mw=float(row["delta_mw"]),
                relative_price_per_mwh=float(row["relative_price_per_mwh"]),
            )
            for row in native_rows
        )
        successful_ids = {
            int(row["derived_curve_id"])
            for row in derived_rows
            if row["derived_curve_id"] is not None
        }
        derived_points = tuple(
            TargetPlotPointRecord(
                product=None,
                absolute_requirement_mw=float(row["absolute_requirement_mw"]),
                absolute_price_per_mwh=float(row["absolute_price_per_mwh"]),
                shock_mw=float(row["shock_mw"]),
                relative_price_per_mwh=float(row["relative_price_per_mwh"]),
            )
            for row in derived_rows
            if row["derived_point_id"] is not None
        )
        return TargetPlotHistory(
            asof_state_count=len(state_rows),
            p5_vintage_ids=p5_ids,
            p30_vintage_ids=p30_ids,
            native_points=native_points,
            derived_points=derived_points,
            successful_composite_count=len(successful_ids),
        )

    @staticmethod
    def _asof_from_row(row: sqlite3.Row) -> AsofStateRecord:
        return AsofStateRecord(
            asof_state_id=int(row["asof_state_id"]),
            region_id=str(row["region_id"]),
            target_datetime=parse_nem_datetime(row["target_datetime"]),
            as_of_datetime=parse_nem_datetime(row["as_of_datetime"]),
            latest_p5_vintage_id=row["latest_p5_vintage_id"],
            latest_p30_vintage_id=row["latest_p30_vintage_id"],
            native_target_compatible=bool(row["native_target_compatible"]),
            availability_status=CurveAvailabilityStatus(row["availability_status"]),
        )

    def upsert_derived_curve(
        self,
        asof_state_id: int,
        curve: DerivedCurve,
        *,
        gap_minus_200: float | None,
        gap_plus_200: float | None,
        created_at: datetime | None = None,
    ) -> int:
        """Refresh reproducible derived cache without mutating native records."""
        item = DerivedCurveWrite(
            asof_state_id=asof_state_id,
            curve=curve,
            gap_minus_200=gap_minus_200,
            gap_plus_200=gap_plus_200,
            created_at=created_at,
        )
        with self.connection() as connection, connection:
            return self._upsert_derived_curve(connection, item)

    def upsert_derived_curves(self, items: Iterable[DerivedCurveWrite]) -> tuple[int, ...]:
        """Refresh many derived caches in one all-or-nothing transaction."""
        with self.connection() as connection, connection:
            return tuple(self._upsert_derived_curve(connection, item) for item in items)

    def _upsert_derived_curve(self, connection: sqlite3.Connection, item: DerivedCurveWrite) -> int:
        asof_state_id = item.asof_state_id
        curve = item.curve
        gap_minus_200 = item.gap_minus_200
        gap_plus_200 = item.gap_plus_200
        created_at = item.created_at
        if any(point.method_version != curve.method_version for point in curve.points):
            raise ValueError("derived point method version does not match its curve")
        if any(
            point.source_p5_vintage_id != curve.source_p5_vintage_id
            or point.source_p30_vintage_id != curve.source_p30_vintage_id
            for point in curve.points
        ):
            raise ValueError("derived point source vintages do not match its curve")
        if any(not point.source_points for point in curve.points):
            raise ValueError("every derived point must retain native point lineage")
        timestamp = _now_iso() if created_at is None else to_nem_iso(created_at)
        gap_minus = (
            None if gap_minus_200 is None else _require_finite(gap_minus_200, name="minus-200 gap")
        )
        gap_plus = (
            None if gap_plus_200 is None else _require_finite(gap_plus_200, name="plus-200 gap")
        )
        state = connection.execute(
            "SELECT * FROM asof_state WHERE asof_state_id = ?", (asof_state_id,)
        ).fetchone()
        if state is None:
            raise RecordNotFoundError(f"as-of state {asof_state_id} does not exist")
        if (
            curve.source_p5_vintage_id is not None
            and curve.source_p5_vintage_id != state["latest_p5_vintage_id"]
        ) or (
            curve.source_p30_vintage_id is not None
            and curve.source_p30_vintage_id != state["latest_p30_vintage_id"]
        ):
            raise StorageConflictError("derived curve source vintages do not match as-of state")
        existing = connection.execute(
            """
            SELECT derived_curve_id FROM derived_curve
            WHERE asof_state_id = ? AND method_version = ?
            """,
            (asof_state_id, curve.method_version),
        ).fetchone()
        values = (
            curve.source_p5_vintage_id,
            curve.source_p30_vintage_id,
            curve.status.value,
            curve.failure_reason,
            gap_minus,
            gap_plus,
            timestamp,
        )
        if existing is None:
            cursor = connection.execute(
                """
                INSERT INTO derived_curve (
                    asof_state_id, method_version, source_p5_vintage_id,
                    source_p30_vintage_id, fusion_status, failure_reason,
                    gap_minus_200, gap_plus_200, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (asof_state_id, curve.method_version, *values),
            )
            derived_curve_id = int(cursor.lastrowid)
        else:
            derived_curve_id = int(existing["derived_curve_id"])
            connection.execute(
                """
                UPDATE derived_curve
                SET source_p5_vintage_id = ?, source_p30_vintage_id = ?,
                    fusion_status = ?, failure_reason = ?, gap_minus_200 = ?,
                    gap_plus_200 = ?, created_at = ?
                WHERE derived_curve_id = ?
                """,
                (*values, derived_curve_id),
            )
            connection.execute(
                "DELETE FROM derived_point WHERE derived_curve_id = ?",
                (derived_curve_id,),
            )
        self._insert_derived_points(connection, derived_curve_id, curve.points)
        return derived_curve_id

    @staticmethod
    def _insert_derived_points(
        connection: sqlite3.Connection,
        derived_curve_id: int,
        points: tuple[DerivedCurvePoint, ...],
    ) -> None:
        for point in sorted(points, key=lambda item: item.ordinal):
            cursor = connection.execute(
                """
                INSERT INTO derived_point (
                    derived_curve_id, ordinal, shock_mw, absolute_requirement_mw,
                    absolute_price_per_mwh, relative_price_per_mwh, point_origin,
                    source_p5_vintage_id, source_p30_vintage_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    derived_curve_id,
                    point.ordinal,
                    _require_finite(point.shock_mw, name="derived shock"),
                    _require_finite(point.absolute_requirement_mw, name="derived requirement"),
                    _require_finite(point.absolute_price_per_mwh, name="derived price"),
                    _require_finite(point.relative_price_per_mwh, name="derived relative price"),
                    point.origin.value,
                    point.source_p5_vintage_id,
                    point.source_p30_vintage_id,
                ),
            )
            point_id = int(cursor.lastrowid)
            for source in point.source_points:
                native = connection.execute(
                    "SELECT vintage_id FROM curve_point WHERE curve_point_id = ?",
                    (source.native_point_id,),
                ).fetchone()
                if native is None:
                    raise RecordNotFoundError(
                        f"native curve point {source.native_point_id} does not exist"
                    )
                if int(native["vintage_id"]) not in {
                    point.source_p5_vintage_id,
                    point.source_p30_vintage_id,
                }:
                    raise StorageConflictError(
                        f"lineage point {source.native_point_id} is outside source vintages"
                    )
                connection.execute(
                    """
                    INSERT INTO derived_point_source (
                        derived_point_id, native_curve_point_id, lineage_role
                    ) VALUES (?, ?, ?)
                    """,
                    (point_id, source.native_point_id, source.lineage_role),
                )

    def load_derived_curve(self, asof_state_id: int, method_version: str) -> DerivedCurve | None:
        with self.connection(read_only=True) as connection:
            header = connection.execute(
                """
                SELECT * FROM derived_curve
                WHERE asof_state_id = ? AND method_version = ?
                """,
                (asof_state_id, method_version),
            ).fetchone()
            if header is None:
                return None
            point_rows = connection.execute(
                """
                SELECT * FROM derived_point
                WHERE derived_curve_id = ? ORDER BY ordinal
                """,
                (header["derived_curve_id"],),
            ).fetchall()
            points: list[DerivedCurvePoint] = []
            for row in point_rows:
                source_rows = connection.execute(
                    """
                    SELECT native_curve_point_id, lineage_role
                    FROM derived_point_source
                    WHERE derived_point_id = ?
                    ORDER BY lineage_role, native_curve_point_id
                    """,
                    (row["derived_point_id"],),
                ).fetchall()
                points.append(
                    DerivedCurvePoint(
                        point_id=int(row["derived_point_id"]),
                        ordinal=int(row["ordinal"]),
                        shock_mw=float(row["shock_mw"]),
                        absolute_requirement_mw=float(row["absolute_requirement_mw"]),
                        absolute_price_per_mwh=float(row["absolute_price_per_mwh"]),
                        relative_price_per_mwh=float(row["relative_price_per_mwh"]),
                        origin=PointOrigin(row["point_origin"]),
                        source_p5_vintage_id=int(row["source_p5_vintage_id"]),
                        source_p30_vintage_id=int(row["source_p30_vintage_id"]),
                        source_points=tuple(
                            NativePointReference(
                                native_point_id=int(source["native_curve_point_id"]),
                                lineage_role=str(source["lineage_role"]),
                            )
                            for source in source_rows
                        ),
                        method_version=str(header["method_version"]),
                    )
                )
        support = (
            None
            if not points
            else (min(point.shock_mw for point in points), max(point.shock_mw for point in points))
        )
        return DerivedCurve(
            derived_curve_id=int(header["derived_curve_id"]),
            method_version=str(header["method_version"]),
            status=FusionStatus(header["fusion_status"]),
            failure_reason=header["failure_reason"],
            source_p5_vintage_id=header["source_p5_vintage_id"],
            source_p30_vintage_id=header["source_p30_vintage_id"],
            points=tuple(points),
            support_mw=support,
        )

    def derived_gaps(
        self, asof_state_id: int, method_version: str
    ) -> tuple[float | None, float | None] | None:
        with self.connection(read_only=True) as connection:
            row = connection.execute(
                """
                SELECT gap_minus_200, gap_plus_200 FROM derived_curve
                WHERE asof_state_id = ? AND method_version = ?
                """,
                (asof_state_id, method_version),
            ).fetchone()
        if row is None:
            return None
        return row["gap_minus_200"], row["gap_plus_200"]

    def record_build_warning(self, build_run_id: int, warning: BuildWarning) -> int:
        with self.connection() as connection, connection:
            cursor = connection.execute(
                """
                INSERT INTO build_warning (
                    build_run_id, code, message, source, target_datetime
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (
                    build_run_id,
                    warning.code,
                    warning.message,
                    warning.source,
                    _optional_iso(warning.target_datetime),
                ),
            )
            return int(cursor.lastrowid)

    def record_rejection(
        self,
        *,
        build_run_id: int,
        source_table: str,
        reason_code: str,
        reason: str,
        source_id: int | None = None,
        source_member: str | None = None,
        source_row: int | None = None,
        target_datetime: datetime | None = None,
    ) -> int:
        with self.connection() as connection, connection:
            cursor = connection.execute(
                """
                INSERT INTO source_rejection (
                    build_run_id, source_id, source_table, source_member,
                    source_row, target_datetime, reason_code, reason
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    build_run_id,
                    source_id,
                    source_table,
                    source_member,
                    source_row,
                    _optional_iso(target_datetime),
                    reason_code,
                    reason,
                ),
            )
            return int(cursor.lastrowid)

    def table_counts(self) -> dict[str, int]:
        with self.connection(read_only=True) as connection:
            return {
                table: int(connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
                for table in _COUNT_TABLES
            }

    def integrity_report(self) -> IntegrityReport:
        """Run SQLite checks plus explicit duplicate, orphan, and index audits."""
        duplicate_queries = {
            "source_file_url_member": """
                SELECT COUNT(*) FROM (
                    SELECT 1 FROM source_file GROUP BY url, member_name
                    HAVING COUNT(*) > 1
                )
            """,
            "scenario_offset_natural_key": """
                SELECT COUNT(*) FROM (
                    SELECT 1 FROM scenario_offset
                    GROUP BY product, effective_version, scenario_id, region_id
                    HAVING COUNT(*) > 1
                )
            """,
            "curve_vintage_natural_key": """
                SELECT COUNT(*) FROM (
                    SELECT 1 FROM curve_vintage
                    GROUP BY product, run_id, run_timestamp, target_datetime,
                             region_id, intervention HAVING COUNT(*) > 1
                )
            """,
            "curve_point_vintage_shock": """
                SELECT COUNT(*) FROM (
                    SELECT 1 FROM curve_point GROUP BY vintage_id, delta_mw
                    HAVING COUNT(*) > 1
                )
            """,
            "asof_target_state": """
                SELECT COUNT(*) FROM (
                    SELECT 1 FROM asof_state
                    GROUP BY region_id, target_datetime, as_of_datetime
                    HAVING COUNT(*) > 1
                )
            """,
            "derived_state_method": """
                SELECT COUNT(*) FROM (
                    SELECT 1 FROM derived_curve GROUP BY asof_state_id, method_version
                    HAVING COUNT(*) > 1
                )
            """,
            "derived_point_ordinal": """
                SELECT COUNT(*) FROM (
                    SELECT 1 FROM derived_point GROUP BY derived_curve_id, ordinal
                    HAVING COUNT(*) > 1
                )
            """,
            "derived_point_shock": """
                SELECT COUNT(*) FROM (
                    SELECT 1 FROM derived_point GROUP BY derived_curve_id, shock_mw
                    HAVING COUNT(*) > 1
                )
            """,
        }
        orphan_queries = {
            "build_source_build": """
                SELECT COUNT(*) FROM build_source_file link
                LEFT JOIN build_run run ON run.build_run_id = link.build_run_id
                WHERE run.build_run_id IS NULL
            """,
            "build_source_source": """
                SELECT COUNT(*) FROM build_source_file link
                LEFT JOIN source_file source ON source.source_id = link.source_id
                WHERE source.source_id IS NULL
            """,
            "scenario_source": """
                SELECT COUNT(*) FROM scenario_offset item
                LEFT JOIN source_file source ON source.source_id = item.source_id
                WHERE source.source_id IS NULL
            """,
            "curve_point": """
                SELECT COUNT(*) FROM curve_point p
                LEFT JOIN curve_vintage v ON v.vintage_id = p.vintage_id
                WHERE v.vintage_id IS NULL
            """,
            "curve_point_source_mismatch": """
                SELECT COUNT(*) FROM curve_point p
                JOIN curve_vintage v ON v.vintage_id = p.vintage_id
                JOIN source_file s ON s.source_id = p.source_id
                WHERE s.product <> v.product OR s.member_name <> p.source_member
            """,
            "scenario_source_mismatch": """
                SELECT COUNT(*) FROM scenario_offset o
                JOIN source_file s ON s.source_id = o.source_id
                WHERE s.product <> o.product OR s.member_name <> o.source_member
            """,
            "vintage_base_source_mismatch": """
                SELECT COUNT(*) FROM curve_vintage v
                JOIN source_file s ON s.source_id = v.base_source_id
                WHERE s.product <> v.product
            """,
            "vintage_sensitivity_source_mismatch": """
                SELECT COUNT(*) FROM curve_vintage v
                JOIN source_file s ON s.source_id = v.sensitivity_source_id
                WHERE s.product <> v.product
            """,
            "asof_p5": """
                SELECT COUNT(*) FROM asof_state a
                LEFT JOIN curve_vintage v ON v.vintage_id = a.latest_p5_vintage_id
                WHERE a.latest_p5_vintage_id IS NOT NULL AND v.vintage_id IS NULL
            """,
            "asof_p30": """
                SELECT COUNT(*) FROM asof_state a
                LEFT JOIN curve_vintage v ON v.vintage_id = a.latest_p30_vintage_id
                WHERE a.latest_p30_vintage_id IS NOT NULL AND v.vintage_id IS NULL
            """,
            "asof_p5_alignment": """
                SELECT COUNT(*) FROM asof_state a
                JOIN curve_vintage v ON v.vintage_id = a.latest_p5_vintage_id
                WHERE v.product <> 'P5' OR v.target_datetime <> a.target_datetime
                   OR v.region_id <> a.region_id OR v.intervention <> 0
                   OR v.available_at >= a.as_of_datetime
                   OR v.available_at >= a.target_datetime
            """,
            "asof_p30_alignment": """
                SELECT COUNT(*) FROM asof_state a
                JOIN curve_vintage v ON v.vintage_id = a.latest_p30_vintage_id
                WHERE v.product <> 'P30' OR v.target_datetime <> a.target_datetime
                   OR v.region_id <> a.region_id OR v.intervention <> 0
                   OR v.available_at >= a.as_of_datetime
                   OR v.available_at >= a.target_datetime
                   OR a.native_target_compatible <> 1
            """,
            "derived_curve": """
                SELECT COUNT(*) FROM derived_curve d
                LEFT JOIN asof_state a ON a.asof_state_id = d.asof_state_id
                WHERE a.asof_state_id IS NULL
            """,
            "derived_point": """
                SELECT COUNT(*) FROM derived_point p
                LEFT JOIN derived_curve d ON d.derived_curve_id = p.derived_curve_id
                WHERE d.derived_curve_id IS NULL
            """,
            "derived_lineage_native": """
                SELECT COUNT(*) FROM derived_point_source s
                LEFT JOIN curve_point p ON p.curve_point_id = s.native_curve_point_id
                WHERE p.curve_point_id IS NULL
            """,
            "derived_lineage_point": """
                SELECT COUNT(*) FROM derived_point_source source
                LEFT JOIN derived_point point
                  ON point.derived_point_id = source.derived_point_id
                WHERE point.derived_point_id IS NULL
            """,
            "build_warning": """
                SELECT COUNT(*) FROM build_warning warning
                LEFT JOIN build_run run ON run.build_run_id = warning.build_run_id
                WHERE run.build_run_id IS NULL
            """,
            "source_rejection_build": """
                SELECT COUNT(*) FROM source_rejection rejection
                LEFT JOIN build_run run ON run.build_run_id = rejection.build_run_id
                WHERE run.build_run_id IS NULL
            """,
            "source_rejection_source": """
                SELECT COUNT(*) FROM source_rejection rejection
                LEFT JOIN source_file source ON source.source_id = rejection.source_id
                WHERE rejection.source_id IS NOT NULL AND source.source_id IS NULL
            """,
        }
        with self.connection(read_only=True) as connection:
            integrity_messages = tuple(
                str(row[0]) for row in connection.execute("PRAGMA integrity_check").fetchall()
            )
            foreign_key_violations = tuple(
                tuple(row) for row in connection.execute("PRAGMA foreign_key_check").fetchall()
            )
            foreign_keys_enabled = bool(connection.execute("PRAGMA foreign_keys").fetchone()[0])
            indexes = {
                str(row["name"])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'index'"
                ).fetchall()
            }
            duplicate_counts = {
                name: int(connection.execute(query).fetchone()[0])
                for name, query in duplicate_queries.items()
            }
            orphan_counts = {
                name: int(connection.execute(query).fetchone()[0])
                for name, query in orphan_queries.items()
            }
        return IntegrityReport(
            integrity_messages=integrity_messages,
            foreign_key_violations=foreign_key_violations,
            duplicate_counts=duplicate_counts,
            orphan_counts=orphan_counts,
            missing_indexes=tuple(sorted(EXPECTED_INDEXES - indexes)),
            foreign_keys_enabled=foreign_keys_enabled,
        )

    check_integrity = integrity_report
