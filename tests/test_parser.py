"""Offline tests for header-driven AEMO CSV and ZIP parsing."""

from __future__ import annotations

import io
import zipfile
from pathlib import Path

import pytest

from nem_curve_explorer.aemo.parse import (
    AemoParseError,
    UnsupportedTableVersion,
    iter_archive_records,
    parse_optional_float,
    parse_source_datetime,
    table_identity,
)
from nem_curve_explorer.config import NEM_TIMEZONE


def write_zip(path: Path, members: dict[str, str | bytes]) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    return path


def nested_zip_bytes(members: dict[str, str | bytes]) -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    return output.getvalue()


def one_record(tmp_path: Path, csv_text: str):
    archive = write_zip(tmp_path / "source.zip", {"PUBLIC_SOURCE.csv": csv_text})
    records = tuple(iter_archive_records(archive))
    assert len(records) == 1
    return records[0]


def test_header_names_drive_parsing_when_columns_are_reordered(tmp_path: Path) -> None:
    record = one_record(
        tmp_path,
        "\n".join(
            (
                "I,P5MIN,PRICESENSITIVITIES,1,RRP,LASTCHANGED,INTERVENTION,"
                "REGION_ID,SETTLEMENTDATE",
                "D,P5MIN,PRICESENSITIVITIES,1,42.125,2026/01/10 12:07:42,0,"
                "NSW1,2026/01/10 12:30:00",
            )
        ),
    )

    assert record.table_name == "P5MIN_PRICESENSITIVITIES"
    assert record.table_version == 1
    assert record.field_names() == (
        "RRP",
        "LASTCHANGED",
        "INTERVENTION",
        "REGION_ID",
        "SETTLEMENTDATE",
    )
    assert record.canonical("REGIONID", required=True) == "NSW1"
    assert record.canonical("TARGET_DATETIME", required=True) == "2026/01/10 12:30:00"
    assert record.canonical("RRP", required=True) == "42.125"
    assert record.source_archive == "source.zip"
    assert record.source_member == "PUBLIC_SOURCE.csv"
    assert record.source_row == 2


def test_multiple_table_headers_are_kept_separate_and_rows_may_be_interleaved(
    tmp_path: Path,
) -> None:
    archive = write_zip(
        tmp_path / "multiple.zip",
        {
            "tables.csv": "\n".join(
                (
                    "I,P5MIN,PRICESENSITIVITIES,1,REGIONID,INTERVENTION,RRP",
                    "I,P5MIN,REGIONSOLUTION,10,RRP,DISPATCHABLELOAD,INTERVENTION,"
                    "REGIONID,TOTALDEMAND",
                    "D,P5MIN,REGIONSOLUTION,10,20.0,7.75,0,NSW1,8950.0",
                    "D,P5MIN,PRICESENSITIVITIES,1,NSW1,0,31.5",
                )
            )
        },
    )

    records = tuple(iter_archive_records(archive))

    assert [record.table_name for record in records] == [
        "P5MIN_REGIONSOLUTION",
        "P5MIN_PRICESENSITIVITIES",
    ]
    assert records[0].table_version == 10
    assert records[0].canonical("TOTALDEMAND") == "8950.0"
    assert records[1].canonical("RRP") == "31.5"
    assert [record.source_row for record in records] == [3, 4]


def test_official_mapping_headers_and_predispatch_metadata_names_are_canonicalised(
    tmp_path: Path,
) -> None:
    archive = write_zip(
        tmp_path / "mapping.zip",
        {
            "mapping.csv": "\n".join(
                (
                    "I,P5MIN,SCENARIODEMAND,1,EFFECTIVEDATE,VERSION_DATETIME,"
                    "SCENARIO,REGIONID,DELTAMW",
                    "D,P5MIN,SCENARIODEMAND,1,2026/01/01 00:00:00,2025/12/01 09:15:00,1,NSW1,200",
                    "I,PREDISPATCH,SCENARIO_DEMAND,1,EFFECTIVEDATE,VERSIONNO,"
                    "SCENARIO,REGIONID,DELTAMW",
                    "D,PREDISPATCH,SCENARIO_DEMAND,1,2026/01/01 00:00:00,7,4,NSW1,-200",
                    "I,PREDISPATCH,SCENARIO_DEMAND_TRK,1,EFFECTIVEDATE,VERSIONNO",
                    "D,PREDISPATCH,SCENARIO_DEMAND_TRK,1,2026/01/01 00:00:00,7",
                )
            )
        },
    )

    p5, p30, p30_tracker = tuple(iter_archive_records(archive))

    assert p5.table_name == "P5MIN_SCENARIODEMAND"
    assert p5.canonical("EFFECTIVE_FROM", required=True) == "2026/01/01 00:00:00"
    assert p5.canonical("EFFECTIVE_VERSION", required=True) == "2025/12/01 09:15:00"
    assert p5.canonical("SCENARIOID", required=True) == "1"
    assert p30.table_name == "PREDISPATCHSCENARIODEMAND"
    assert p30.canonical("EFFECTIVE_VERSION", required=True) == "7"
    assert p30.canonical("SCENARIOID", required=True) == "4"
    assert p30_tracker.table_name == "PREDISPATCHSCENARIODEMANDTRK"


def test_non_intervention_filter_is_default_and_can_be_disabled(tmp_path: Path) -> None:
    archive = write_zip(
        tmp_path / "intervention.zip",
        {
            "rows.csv": "\n".join(
                (
                    "I,P5MIN,PRICESENSITIVITIES,1,REGIONID,INTERVENTION,RRP",
                    "D,P5MIN,PRICESENSITIVITIES,1,NSW1,1,999.0",
                    "D,P5MIN,PRICESENSITIVITIES,1,NSW1,0,21.0",
                )
            )
        },
    )

    filtered = tuple(iter_archive_records(archive))
    all_rows = tuple(iter_archive_records(archive, non_intervention_only=False))

    assert [record.canonical("RRP") for record in filtered] == ["21.0"]
    assert [record.canonical("INTERVENTION") for record in all_rows] == ["1", "0"]


@pytest.mark.parametrize(
    ("dataset", "table", "expected"),
    [
        ("P5MIN", "PRICESENSITIVITIES", "P5MIN_PRICESENSITIVITIES"),
        ("P5MIN", "P5MIN_PRICESENSITIVITIES", "P5MIN_PRICESENSITIVITIES"),
        ("PREDISPATCHPRICE", "PREDISPATCHPRICE", "PREDISPATCHPRICE"),
    ],
)
def test_table_identity_uses_aemo_metadata(dataset: str, table: str, expected: str) -> None:
    assert table_identity(dataset, table) == expected


def test_unsupported_table_and_version_are_explicitly_rejected(tmp_path: Path) -> None:
    unsupported_table = write_zip(
        tmp_path / "unsupported-table.zip",
        {
            "rows.csv": "\n".join(
                (
                    "I,UNREVIEWED,TABLE,1,VALUE",
                    "D,UNREVIEWED,TABLE,1,42",
                )
            )
        },
    )
    unsupported_version = write_zip(
        tmp_path / "unsupported-version.zip",
        {
            "rows.csv": "\n".join(
                (
                    "I,P5MIN,PRICESENSITIVITIES,99,RRP",
                    "D,P5MIN,PRICESENSITIVITIES,99,42",
                )
            )
        },
    )

    with pytest.raises(UnsupportedTableVersion, match="Unsupported AEMO table UNREVIEWED_TABLE"):
        tuple(iter_archive_records(unsupported_table))
    with pytest.raises(
        UnsupportedTableVersion, match="Unsupported version 99 for P5MIN_PRICESENSITIVITIES"
    ):
        tuple(iter_archive_records(unsupported_version))


def test_early_table_filter_skips_an_unrequested_unreviewed_table(tmp_path: Path) -> None:
    archive = write_zip(
        tmp_path / "mixed.zip",
        {
            "rows.csv": "\n".join(
                (
                    "I,UNREVIEWED,TABLE,7,VALUE",
                    "I,P5MIN,PRICESENSITIVITIES,1,RRP",
                    "D,UNREVIEWED,TABLE,7,ignored",
                    "D,P5MIN,PRICESENSITIVITIES,1,42.0",
                )
            )
        },
    )

    records = tuple(
        iter_archive_records(
            archive,
            allowed_tables=frozenset({"P5MIN_PRICESENSITIVITIES"}),
        )
    )

    assert len(records) == 1
    assert records[0].canonical("RRP") == "42.0"


def test_optional_numeric_and_source_datetime_parsing_preserve_blanks_and_aest(
    tmp_path: Path,
) -> None:
    record = one_record(
        tmp_path,
        "\n".join(
            (
                "I,P5MIN,PRICESENSITIVITIES,1,RRP,LASTCHANGED",
                "D,P5MIN,PRICESENSITIVITIES,1,12.18288,2026-01-10 12:08:25.123456",
            )
        ),
    )

    assert parse_optional_float(
        record.canonical("RRP"), field="RRP", record=record
    ) == pytest.approx(12.18288)
    assert parse_optional_float("", field="RRP", record=record) is None
    assert parse_optional_float(None, field="RRP", record=record) is None
    parsed = parse_source_datetime(
        record.canonical("LASTCHANGED"), field="LASTCHANGED", record=record
    )
    assert parsed.isoformat() == "2026-01-10T12:08:25.123456+10:00"
    assert parsed.tzinfo is NEM_TIMEZONE


@pytest.mark.parametrize("value", ["not-a-number", "NaN", "Infinity", "-Infinity"])
def test_invalid_or_non_finite_numeric_values_are_rejected(tmp_path: Path, value: str) -> None:
    record = one_record(
        tmp_path,
        "\n".join(
            (
                "I,P5MIN,PRICESENSITIVITIES,1,RRP",
                f"D,P5MIN,PRICESENSITIVITIES,1,{value}",
            )
        ),
    )

    with pytest.raises(AemoParseError, match="RRP"):
        parse_optional_float(value, field="RRP", record=record)


@pytest.mark.parametrize("value", [None, "", "not-a-date"])
def test_blank_or_invalid_required_source_datetime_is_rejected(
    tmp_path: Path, value: str | None
) -> None:
    record = one_record(
        tmp_path,
        "\n".join(
            (
                "I,P5MIN,PRICESENSITIVITIES,1,RRP",
                "D,P5MIN,PRICESENSITIVITIES,1,1.0",
            )
        ),
    )

    with pytest.raises(AemoParseError, match=r"LASTCHANGED.*datetime|datetime.*LASTCHANGED"):
        parse_source_datetime(value, field="LASTCHANGED", record=record)


def test_missing_required_canonical_header_reports_provenance(tmp_path: Path) -> None:
    record = one_record(
        tmp_path,
        "\n".join(
            (
                "I,P5MIN,PRICESENSITIVITIES,1,RRP",
                "D,P5MIN,PRICESENSITIVITIES,1,20.0",
            )
        ),
    )

    with pytest.raises(
        AemoParseError,
        match=r"PUBLIC_SOURCE\.csv:2 P5MIN_PRICESENSITIVITIES lacks required header REGIONID",
    ):
        record.canonical("REGIONID", required=True)


@pytest.mark.parametrize(
    "csv_text",
    [
        "D,P5MIN,PRICESENSITIVITIES,1,42.0",
        "I,P5MIN,PRICESENSITIVITIES,1,RRP,RRP\nD,P5MIN,PRICESENSITIVITIES,1,1.0,2.0",
        "I,P5MIN,PRICESENSITIVITIES,1,RRP,REGIONID\nD,P5MIN,PRICESENSITIVITIES,1,1.0",
        "I,P5MIN,PRICESENSITIVITIES,invalid,RRP",
    ],
)
def test_malformed_metadata_header_or_row_shape_fails_loudly(tmp_path: Path, csv_text: str) -> None:
    archive = write_zip(tmp_path / "malformed.zip", {"rows.csv": csv_text})

    with pytest.raises(AemoParseError):
        tuple(iter_archive_records(archive))


def test_parser_is_lazy_and_does_not_read_later_rows_before_first_yield(tmp_path: Path) -> None:
    archive = write_zip(
        tmp_path / "streaming.zip",
        {
            "large.csv": "\n".join(
                (
                    "I,P5MIN,PRICESENSITIVITIES,1,RRP",
                    "D,P5MIN,PRICESENSITIVITIES,1,1.0",
                    "D,P5MIN,PRICESENSITIVITIES,not-an-integer,2.0",
                )
            )
        },
    )

    records = iter_archive_records(archive)
    assert next(records).canonical("RRP") == "1.0"
    with pytest.raises(AemoParseError, match="invalid table version"):
        next(records)


def test_representative_zip_is_streamed_in_stable_member_and_row_order(tmp_path: Path) -> None:
    rows = ["I,P5MIN,PRICESENSITIVITIES,1,REGIONID,INTERVENTION,RRP"]
    rows.extend(f"D,P5MIN,PRICESENSITIVITIES,1,NSW1,0,{index}.5" for index in range(1_000))
    archive = write_zip(
        tmp_path / "representative.zip",
        {"a.csv": "\n".join(rows), "notes.txt": "ignored"},
    )

    records = iter_archive_records(archive)
    first = next(records)
    remaining = sum(1 for _ in records)

    assert first.source_row == 2
    assert first.canonical("RRP") == "0.5"
    assert remaining == 999


def test_explicit_nested_zip_member_is_parsed_without_extraction(tmp_path: Path) -> None:
    nested = nested_zip_bytes(
        {
            "publication/rows.csv": "\n".join(
                (
                    "I,PREDISPATCH,PRICESENSITIVITIES,1,REGIONID,INTERVENTION,RRP",
                    "D,PREDISPATCH,PRICESENSITIVITIES,1,NSW1,0,12.5",
                )
            )
        }
    )
    archive = write_zip(tmp_path / "monthly.zip", {"publication.zip": nested})

    records = tuple(iter_archive_records(archive))

    assert len(records) == 1
    assert records[0].table_name == "PREDISPATCHPRICESENSITIVITIES"
    assert records[0].source_archive == "monthly.zip"
    assert records[0].source_member == "publication.zip!publication/rows.csv"


@pytest.mark.parametrize(
    "unsafe_name",
    [
        "../escape.csv",
        "folder/../../escape.csv",
        "/absolute.csv",
        "C:/escape.csv",
        "..\\escape.csv",
    ],
)
def test_unsafe_outer_zip_member_paths_are_rejected(tmp_path: Path, unsafe_name: str) -> None:
    archive = write_zip(tmp_path / "unsafe.zip", {unsafe_name: "ignored"})

    with pytest.raises(AemoParseError, match="Unsafe ZIP member path"):
        tuple(iter_archive_records(archive))


def test_unsafe_nested_zip_member_path_is_rejected(tmp_path: Path) -> None:
    nested = nested_zip_bytes({"../escape.csv": "ignored"})
    archive = write_zip(tmp_path / "unsafe-nested.zip", {"publication.zip": nested})

    with pytest.raises(AemoParseError, match="Unsafe ZIP member path"):
        tuple(iter_archive_records(archive))


def test_invalid_outer_and_nested_zip_files_raise_parser_errors(tmp_path: Path) -> None:
    invalid_outer = tmp_path / "invalid.zip"
    invalid_outer.write_bytes(b"this is not a ZIP")
    invalid_nested = write_zip(
        tmp_path / "invalid-nested.zip", {"publication.zip": b"this is not a nested ZIP"}
    )

    with pytest.raises(AemoParseError, match="Invalid ZIP"):
        tuple(iter_archive_records(invalid_outer))
    with pytest.raises(AemoParseError, match="Invalid nested ZIP"):
        tuple(iter_archive_records(invalid_nested))
