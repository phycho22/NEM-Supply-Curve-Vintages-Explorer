from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict
from datetime import date
from pathlib import Path

import pytest

import nem_curve_explorer.storage.sqlite_store as sqlite_store_module
from nem_curve_explorer.storage.sqlite_store import SCHEMA_VERSION, SQLiteStore


def _create_populated_v1_database(database_path: Path) -> None:
    schema_path = (
        Path(__file__).resolve().parents[1]
        / "src"
        / "nem_curve_explorer"
        / "storage"
        / "schema.sql"
    )
    schema = schema_path.read_text(encoding="utf-8")
    allowed_regions = (
        "region_id TEXT NOT NULL CHECK (region_id IN ('NSW1', 'QLD1', 'VIC1', 'SA1', 'TAS1'))"
    )
    assert schema.count(allowed_regions) == 3
    schema = schema.replace("('schema_version', '2')", "('schema_version', '1')")
    schema = schema.replace(
        allowed_regions,
        "region_id TEXT NOT NULL CHECK (region_id = 'NSW1')",
    )

    with sqlite3.connect(database_path) as connection:
        connection.executescript(schema)
        connection.executescript(
            """
            INSERT INTO build_run (
                build_run_id, delivery_date, region_id, started_at, finished_at, status,
                derived_source_start, derived_source_end, manifest_path, database_path,
                target_count, summary
            ) VALUES (
                11, '2026-01-10', 'NSW1', '2026-07-20T01:00:00+10:00',
                '2026-07-20T02:00:00+10:00', 'SUCCESS', '2026-01-09', '2026-01-10',
                'legacy.manifest.json', 'legacy.sqlite3', 288, 'legacy NSW build'
            );

            INSERT INTO build_warning (build_warning_id, build_run_id, code, message)
            VALUES (12, 11, 'LEGACY_WARNING', 'preserve this child row');

            INSERT INTO curve_vintage (
                vintage_id, product, run_id, run_timestamp, available_at,
                availability_basis, target_datetime, region_id, intervention,
                base_requirement_mw, base_rrp_per_mwh, quality_status
            ) VALUES
                (21, 'P5', 'P5-RUN', '2026-01-10T12:20:00+10:00',
                 '2026-01-10T12:22:00+10:00', 'LASTCHANGED_PROXY',
                 '2026-01-10T12:30:00+10:00', 'NSW1', 0, 8957.75, 20.44894, 'VALID'),
                (22, 'P30', 'P30-RUN', '2026-01-10T12:00:00+10:00',
                 '2026-01-10T12:08:25+10:00', 'ARCHIVE_FILENAME_TIMESTAMP',
                 '2026-01-10T12:30:00+10:00', 'NSW1', 0, 8924.35, 12.18288, 'VALID');

            INSERT INTO curve_point (
                curve_point_id, vintage_id, scenario_id, delta_mw,
                absolute_requirement_mw, scenario_rrp_per_mwh, relative_price_per_mwh,
                is_base, point_origin, quality_status, source_member, source_row,
                source_column, source_point_key
            ) VALUES
                (31, 21, NULL, 0.0, 8957.75, 20.44894, 0.0,
                 1, 'P5_DIRECT', 'VALID', 'p5.csv', 1, 'RRP', 'legacy:p5:base'),
                (32, 22, NULL, 0.0, 8924.35, 12.18288, 0.0,
                 1, 'P30_DIRECT', 'VALID', 'p30.csv', 1, 'RRP', 'legacy:p30:base');

            INSERT INTO asof_state (
                asof_state_id, region_id, target_datetime, as_of_datetime,
                latest_p5_vintage_id, latest_p30_vintage_id,
                native_target_compatible, availability_status
            ) VALUES (
                41, 'NSW1', '2026-01-10T12:30:00+10:00',
                '2026-01-10T12:29:59+10:00', 21, 22, 1, 'AVAILABLE'
            );

            INSERT INTO derived_curve (
                derived_curve_id, asof_state_id, method_version,
                source_p5_vintage_id, source_p30_vintage_id, fusion_status, created_at
            ) VALUES (
                51, 41, 'p5_anchor_p30_shape_v1', 21, 22,
                'COMPOSITE_AVAILABLE_UNCALIBRATED', '2026-07-20T02:00:00+10:00'
            );

            INSERT INTO derived_point (
                derived_point_id, derived_curve_id, ordinal, shock_mw,
                absolute_requirement_mw, absolute_price_per_mwh, relative_price_per_mwh,
                point_origin, source_p5_vintage_id, source_p30_vintage_id
            ) VALUES (
                61, 51, 0, 0.0, 8957.75, 20.44894, 0.0,
                'P5_DIRECT', 21, 22
            );

            INSERT INTO derived_point_source (
                derived_point_id, native_curve_point_id, lineage_role
            ) VALUES
                (61, 31, 'P5_DIRECT'),
                (61, 32, 'P30_BASE');
            """
        )


def _write_legacy_success_manifest(database_path: Path) -> Path:
    manifest_path = database_path.with_name("2026-01-10.manifest.json").resolve()
    resolved_database = database_path.resolve()
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            "UPDATE build_run SET manifest_path = ?, database_path = ? WHERE build_run_id = 11",
            (str(manifest_path), str(resolved_database)),
        )
    integrity = asdict(SQLiteStore(database_path).integrity_report())
    manifest_path.write_text(
        json.dumps(
            {
                "manifest_schema_version": "1",
                "database_schema_version": "1",
                "requested_delivery_day": "2026-01-10",
                "region": "NSW1",
                "build_status": "SUCCESS",
                "candidate_source_coverage": {
                    "source_start": "2026-01-09",
                    "source_end": "2026-01-10",
                },
                "database_integrity": integrity,
                "build_result": {
                    "delivery_date": "2026-01-10",
                    "region_id": "NSW1",
                    "derived_source_start": "2026-01-09",
                    "derived_source_end": "2026-01-10",
                    "source_file_count": 0,
                    "source_member_count": 0,
                    "source_record_count": 0,
                    "target_count": 288,
                    "p5_vintage_count": 0,
                    "p30_vintage_count": 0,
                    "native_point_count": 0,
                    "as_of_state_count": 0,
                    "composite_available_count": 0,
                    "warning_count": 0,
                    "rejection_count": 0,
                    "fusion_failure_count": 0,
                    "manifest_path": str(manifest_path),
                    "database_path": str(resolved_database),
                    "status": "SUCCESS",
                    "summary": "legacy NSW build",
                },
            }
        ),
        encoding="utf-8",
    )
    return manifest_path


def _table_signature(database_path: Path, table_name: str) -> tuple[object, ...]:
    with sqlite3.connect(database_path) as connection:
        return (
            connection.execute(f"PRAGMA table_xinfo({table_name})").fetchall(),
            connection.execute(f"PRAGMA foreign_key_list({table_name})").fetchall(),
            connection.execute(f"PRAGMA index_list({table_name})").fetchall(),
        )


def test_v1_to_v2_migration_preserves_ids_lineage_and_supports_region_coexistence(
    tmp_path: Path,
) -> None:
    database_path = tmp_path / "curves.sqlite3"
    _create_populated_v1_database(database_path)
    manifest_path = _write_legacy_success_manifest(database_path)
    legacy_manifest_bytes = manifest_path.read_bytes()
    store = SQLiteStore(database_path)

    store.initialize()

    assert store.schema_version() == SCHEMA_VERSION == "2"
    with store.connection() as connection, connection:
        assert connection.execute("SELECT build_run_id FROM build_run").fetchone()[0] == 11
        assert [
            int(row[0])
            for row in connection.execute(
                "SELECT vintage_id FROM curve_vintage ORDER BY vintage_id"
            ).fetchall()
        ] == [21, 22]
        assert connection.execute("SELECT asof_state_id FROM asof_state").fetchone()[0] == 41
        assert connection.execute("SELECT derived_curve_id FROM derived_curve").fetchone()[0] == 51
        assert connection.execute("SELECT derived_point_id FROM derived_point").fetchone()[0] == 61
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM derived_point_source WHERE derived_point_id = 61"
            ).fetchone()[0]
            == 2
        )
        assert connection.execute("SELECT build_run_id FROM build_warning").fetchone()[0] == 11

        connection.execute(
            """
            INSERT INTO build_run (
                delivery_date, region_id, started_at, status, derived_source_start,
                derived_source_end, manifest_path, database_path
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                "2026-01-10",
                "QLD1",
                "2026-07-21T01:00:00+10:00",
                "RUNNING",
                "2026-01-09",
                "2026-01-10",
                "2026-01-10.QLD1.manifest.json",
                str(database_path),
            ),
        )
        connection.execute(
            """
            INSERT INTO curve_vintage (
                product, run_id, run_timestamp, available_at, availability_basis,
                target_datetime, region_id, intervention, base_requirement_mw,
                base_rrp_per_mwh, quality_status
            ) VALUES ('P5', 'P5-RUN', '2026-01-10T12:20:00+10:00',
                      '2026-01-10T12:22:00+10:00', 'LASTCHANGED_PROXY',
                      '2026-01-10T12:30:00+10:00', 'QLD1', 0, 8000.0, 25.0, 'VALID')
            """
        )
        qld_vintage_id = int(connection.execute("SELECT last_insert_rowid()").fetchone()[0])
        connection.execute(
            """
            INSERT INTO asof_state (
                region_id, target_datetime, as_of_datetime, latest_p5_vintage_id,
                native_target_compatible, availability_status
            ) VALUES ('QLD1', '2026-01-10T12:30:00+10:00',
                      '2026-01-10T12:29:59+10:00', ?, 1, 'AVAILABLE')
            """,
            (qld_vintage_id,),
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                """
                INSERT INTO build_run (
                    delivery_date, region_id, started_at, status, derived_source_start,
                    derived_source_end, manifest_path, database_path
                ) VALUES ('2026-01-10', 'WA1', '2026-07-21T01:00:00+10:00',
                          'RUNNING', '2026-01-09', '2026-01-10', 'wa.json', 'wa.sqlite3')
                """
            )

    assert store.integrity_report().ok
    assert store.available_delivery_days(region_id="NSW1") == (date(2026, 1, 10),)
    assert manifest_path.read_bytes() == legacy_manifest_bytes
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["database_schema_version"] == "1"
    before = store.table_counts()
    store.initialize()
    assert store.table_counts() == before
    assert store.integrity_report().ok

    fresh_path = tmp_path / "fresh-v2.sqlite3"
    SQLiteStore(fresh_path).initialize()
    for table_name in ("build_run", "curve_vintage", "asof_state"):
        assert _table_signature(database_path, table_name) == _table_signature(
            fresh_path, table_name
        )


def test_v1_to_v2_migration_rolls_back_as_one_transaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = tmp_path / "rollback.sqlite3"
    _create_populated_v1_database(database_path)
    migration_sql = sqlite_store_module._SCHEMA_V1_TO_V2
    monkeypatch.setattr(
        sqlite_store_module,
        "_SCHEMA_V1_TO_V2",
        migration_sql + "\nSELECT * FROM deliberately_missing_migration_table;",
    )

    with pytest.raises(sqlite3.OperationalError, match="deliberately_missing"):
        SQLiteStore(database_path).initialize()

    with sqlite3.connect(database_path) as connection:
        assert connection.execute(
            "SELECT meta_value FROM schema_meta WHERE meta_key = 'schema_version'"
        ).fetchone() == ("1",)
        assert connection.execute(
            "SELECT COUNT(*) FROM curve_vintage WHERE vintage_id IN (21, 22)"
        ).fetchone() == (2,)
        assert connection.execute("PRAGMA foreign_key_check").fetchall() == []
        assert connection.execute(
            "SELECT COUNT(*) FROM sqlite_schema WHERE name LIKE '%_v2'"
        ).fetchone() == (0,)

    monkeypatch.setattr(sqlite_store_module, "_SCHEMA_V1_TO_V2", migration_sql)
    store = SQLiteStore(database_path)
    store.initialize()
    assert store.schema_version() == "2"
    assert store.integrity_report().ok
