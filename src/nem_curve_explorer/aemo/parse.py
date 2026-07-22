"""Header-driven streaming parser for retained AEMO CSV ZIP members."""

from __future__ import annotations

import csv
import io
import math
import tempfile
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

from nem_curve_explorer.config import NEM_TIMEZONE, parse_nem_datetime

PARSER_VERSION = "aemo_header_stream_v1"

# Exact versions are intentionally explicit. Additional versions require a
# reviewed alias/header fixture before being accepted.
SUPPORTED_TABLE_VERSIONS: dict[str, frozenset[int]] = {
    "P5MIN_SCENARIODEMAND": frozenset({1}),
    "P5MIN_SCENARIODEMANDTRK": frozenset({1}),
    "P5MIN_PRICESENSITIVITIES": frozenset({1}),
    "P5MIN_REGIONSOLUTION": frozenset({10}),
    "PREDISPATCHSCENARIODEMAND": frozenset({1}),
    "PREDISPATCHSCENARIODEMANDTRK": frozenset({1}),
    "PREDISPATCHPRICESENSITIVITIES": frozenset({1}),
    "PREDISPATCHPRICE": frozenset({2}),
    "PREDISPATCHREGIONSUM": frozenset({9}),
}

# Canonical names are looked up from actual header labels, never positions.
HEADER_ALIASES: dict[str, tuple[str, ...]] = {
    "REGIONID": ("REGIONID", "REGION_ID"),
    "INTERVENTION": ("INTERVENTION",),
    "RUN_DATETIME": ("RUN_DATETIME", "RUNDATETIME", "PREDISPATCHSEQNO"),
    "TARGET_DATETIME": (
        "INTERVAL_DATETIME",
        "INTERVALDATETIME",
        "SETTLEMENTDATE",
        "DATETIME",
        "PERIODID",
    ),
    "LASTCHANGED": ("LASTCHANGED",),
    "RRP": ("RRP",),
    "TOTALDEMAND": ("TOTALDEMAND", "TOTAL_DEMAND"),
    "DISPATCHABLELOAD": ("DISPATCHABLELOAD", "DISPATCHABLE_LOAD"),
    "SCENARIOID": (
        "SCENARIOID",
        "SCENARIO_ID",
        "DEMANDSCENARIO",
        "SCENARIO",
    ),
    "EFFECTIVE_VERSION": (
        "EFFECTIVE_VERSION",
        "VERSIONNO",
        "VERSION_DATETIME",
        "SCENARIODEMANDTRK",
        "DEMANDSCENARIOVERSION",
    ),
    "EFFECTIVE_FROM": (
        "EFFECTIVEFROM",
        "EFFECTIVE_FROM",
        "EFFECTIVEDATE",
        "STARTDATE",
    ),
    "EFFECTIVE_TO": ("EFFECTIVETO", "EFFECTIVE_TO", "ENDDATE"),
    "DELTA_MW": ("DEMANDDELTA", "DEMAND_DELTA", "DELTAMW", "DELTA_MW"),
}

# The second AEMO metadata field is a dataset, and the third is a table name.
# P5 table identifiers retain an underscore after ``P5MIN`` while retained
# predispatch table/report names do not. Keep the reviewed spellings explicit
# instead of guessing from filename-like concatenation.
TABLE_IDENTITIES: dict[tuple[str, str], str] = {
    ("P5MIN", "SCENARIODEMAND"): "P5MIN_SCENARIODEMAND",
    ("P5MIN", "SCENARIODEMANDTRK"): "P5MIN_SCENARIODEMANDTRK",
    ("P5MIN", "PRICESENSITIVITIES"): "P5MIN_PRICESENSITIVITIES",
    ("P5MIN", "REGIONSOLUTION"): "P5MIN_REGIONSOLUTION",
    ("PREDISPATCH", "SCENARIODEMAND"): "PREDISPATCHSCENARIODEMAND",
    ("PREDISPATCH", "SCENARIODEMANDTRK"): "PREDISPATCHSCENARIODEMANDTRK",
    ("PREDISPATCH", "SCENARIO_DEMAND"): "PREDISPATCHSCENARIODEMAND",
    ("PREDISPATCH", "SCENARIO_DEMAND_TRK"): "PREDISPATCHSCENARIODEMANDTRK",
    ("PREDISPATCH", "PRICESENSITIVITIES"): "PREDISPATCHPRICESENSITIVITIES",
    ("PREDISPATCH", "PRICE"): "PREDISPATCHPRICE",
    ("PREDISPATCH", "REGION_PRICES"): "PREDISPATCHPRICE",
    ("PREDISPATCH", "REGIONSUM"): "PREDISPATCHREGIONSUM",
    ("PREDISPATCH", "REGION_SOLUTION"): "PREDISPATCHREGIONSUM",
}


class AemoParseError(ValueError):
    """Raised for malformed or unsupported retained AEMO source records."""


class UnsupportedTableVersion(AemoParseError):
    """Raised when a table version has not been explicitly reviewed."""


@dataclass(frozen=True, slots=True)
class ParsedAemoRecord:
    table_name: str
    table_version: int
    fields: tuple[tuple[str, str], ...]
    source_archive: str
    source_member: str
    source_row: int

    def field_names(self) -> tuple[str, ...]:
        return tuple(name for name, _ in self.fields)

    def get(self, name: str, default: str | None = None) -> str | None:
        wanted = name.upper()
        for field_name, value in self.fields:
            if field_name == wanted:
                return value
        return default

    def canonical(self, name: str, *, required: bool = False) -> str | None:
        aliases = HEADER_ALIASES.get(name, (name,))
        for alias in aliases:
            value = self.get(alias)
            if value is not None:
                return value
        if required:
            raise AemoParseError(
                f"{self.source_member}:{self.source_row} {self.table_name} lacks "
                f"required header {name}; actual headers: {', '.join(self.field_names())}"
            )
        return None


def table_identity(dataset: str, table: str) -> str:
    dataset = dataset.strip().upper()
    table = table.strip().upper()
    reviewed = TABLE_IDENTITIES.get((dataset, table))
    if reviewed is not None:
        return reviewed
    if table.startswith(dataset + "_") or dataset == table:
        return table
    if table.startswith(dataset):
        return table
    return f"{dataset}_{table}"


def _validate_member_name(name: str) -> None:
    normalised = name.replace("\\", "/")
    member = PurePosixPath(normalised)
    windows_member = PureWindowsPath(normalised)
    if (
        member.is_absolute()
        or windows_member.drive
        or ".." in member.parts
        or normalised.startswith("/")
    ):
        raise AemoParseError(f"Unsafe ZIP member path: {name!r}")


def _iter_csv_stream(
    binary: io.BufferedIOBase,
    *,
    source_archive: str,
    source_member: str,
    allowed_tables: frozenset[str] | None,
    non_intervention_only: bool,
) -> Iterator[ParsedAemoRecord]:
    text = io.TextIOWrapper(binary, encoding="utf-8-sig", errors="strict", newline="")
    reader = csv.reader(text)
    headers: dict[tuple[str, str, int], tuple[str, ...]] = {}
    try:
        try:
            for row_number, row in enumerate(reader, start=1):
                if not row:
                    continue
                record_type = row[0].strip().upper()
                if record_type not in {"I", "D"}:
                    continue
                if len(row) < 4:
                    raise AemoParseError(
                        f"{source_member}:{row_number} has fewer than four metadata columns"
                    )
                dataset = row[1].strip().upper()
                table = row[2].strip().upper()
                try:
                    version = int(row[3].strip())
                except ValueError as exc:
                    raise AemoParseError(
                        f"{source_member}:{row_number} has invalid table version {row[3]!r}"
                    ) from exc
                identity = table_identity(dataset, table)
                key = (dataset, table, version)
                if record_type == "I":
                    columns = tuple(column.strip().upper() for column in row[4:])
                    if len(columns) != len(set(columns)):
                        raise AemoParseError(
                            f"{source_member}:{row_number} header contains duplicate column names"
                        )
                    headers[key] = columns
                    continue
                if allowed_tables is not None and identity not in allowed_tables:
                    continue
                if identity not in SUPPORTED_TABLE_VERSIONS:
                    raise UnsupportedTableVersion(
                        f"Unsupported AEMO table {identity} at {source_member}:{row_number}"
                    )
                if version not in SUPPORTED_TABLE_VERSIONS[identity]:
                    raise UnsupportedTableVersion(
                        f"Unsupported version {version} for {identity} at "
                        f"{source_member}:{row_number}"
                    )
                if key not in headers:
                    raise AemoParseError(
                        f"{source_member}:{row_number} data appeared before its I header for "
                        f"{identity} v{version}"
                    )
                columns = headers[key]
                values = row[4:]
                if len(values) != len(columns):
                    raise AemoParseError(
                        f"{source_member}:{row_number} has {len(values)} values for "
                        f"{len(columns)} header columns"
                    )
                fields = tuple(zip(columns, (value.strip() for value in values), strict=True))
                record = ParsedAemoRecord(
                    table_name=identity,
                    table_version=version,
                    fields=fields,
                    source_archive=source_archive,
                    source_member=source_member,
                    source_row=row_number,
                )
                if non_intervention_only:
                    intervention = record.canonical("INTERVENTION")
                    if intervention not in (None, "", "0"):
                        continue
                yield record
        except (csv.Error, UnicodeDecodeError) as exc:
            raise AemoParseError(
                f"Malformed CSV text in {source_member} near source row {reader.line_num}: {exc}"
            ) from exc
    finally:
        text.detach()


def iter_archive_records(
    archive_path: Path,
    *,
    allowed_tables: frozenset[str] | None = None,
    non_intervention_only: bool = True,
) -> Iterator[ParsedAemoRecord]:
    """Stream CSV records from safe outer and explicit nested ZIP members."""
    try:
        outer = zipfile.ZipFile(archive_path)
    except (zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
        raise AemoParseError(f"Invalid ZIP archive {archive_path}: {exc}") from exc
    with outer:
        outer_infos = outer.infolist()
        for info in outer_infos:
            _validate_member_name(info.filename)
        for info in outer_infos:
            if info.is_dir():
                continue
            lower_name = info.filename.lower()
            if lower_name.endswith(".csv"):
                with outer.open(info) as member:
                    yield from _iter_csv_stream(
                        member,
                        source_archive=archive_path.name,
                        source_member=info.filename,
                        allowed_tables=allowed_tables,
                        non_intervention_only=non_intervention_only,
                    )
            elif lower_name.endswith(".zip"):
                # Retained report archives sometimes wrap publication ZIPs.
                # A bounded spool preserves streaming behavior and never
                # performs unsafe filesystem extraction.
                with (
                    outer.open(info) as nested_source,
                    tempfile.SpooledTemporaryFile(max_size=8 * 1024 * 1024) as spool,
                ):
                    while chunk := nested_source.read(1024 * 1024):
                        spool.write(chunk)
                    spool.seek(0)
                    try:
                        nested = zipfile.ZipFile(spool)
                    except (zipfile.BadZipFile, zipfile.LargeZipFile) as exc:
                        raise AemoParseError(
                            f"Invalid nested ZIP member {info.filename!r} in {archive_path.name}: "
                            f"{exc}"
                        ) from exc
                    with nested:
                        nested_infos = nested.infolist()
                        for nested_info in nested_infos:
                            _validate_member_name(nested_info.filename)
                        for nested_info in nested_infos:
                            if nested_info.is_dir() or not nested_info.filename.lower().endswith(
                                ".csv"
                            ):
                                continue
                            with nested.open(nested_info) as nested_member:
                                yield from _iter_csv_stream(
                                    nested_member,
                                    source_archive=archive_path.name,
                                    source_member=f"{info.filename}!{nested_info.filename}",
                                    allowed_tables=allowed_tables,
                                    non_intervention_only=non_intervention_only,
                                )


def parse_optional_float(
    value: str | None, *, field: str, record: ParsedAemoRecord
) -> float | None:
    if value is None or not value.strip():
        return None
    try:
        number = float(value)
    except ValueError as exc:
        raise AemoParseError(
            f"{record.source_member}:{record.source_row} invalid {field} numeric value {value!r}"
        ) from exc
    if not math.isfinite(number):
        raise AemoParseError(
            f"{record.source_member}:{record.source_row} non-finite {field} value {value!r}"
        )
    return number


def parse_source_datetime(value: str | None, *, field: str, record: ParsedAemoRecord) -> datetime:
    if value is None or not value.strip():
        raise AemoParseError(
            f"{record.source_member}:{record.source_row} blank required datetime {field}"
        )
    cleaned = value.strip()
    formats = (
        "%Y/%m/%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M:%S.%f",
        "%Y-%m-%d %H:%M:%S.%f",
    )
    for date_format in formats:
        try:
            return datetime.strptime(cleaned, date_format).replace(tzinfo=NEM_TIMEZONE)
        except ValueError:
            continue
    try:
        return parse_nem_datetime(cleaned)
    except ValueError as exc:
        raise AemoParseError(
            f"{record.source_member}:{record.source_row} invalid {field} datetime {value!r}"
        ) from exc
