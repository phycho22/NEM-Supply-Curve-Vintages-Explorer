"""Delivery-day audit boundaries are the exact fixed-AEST interval grid."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from nem_curve_explorer.pipeline.audit import run_delivery_day_audit
from nem_curve_explorer.storage.sqlite_store import SQLiteStore


def _insert_vintage(
    store: SQLiteStore,
    *,
    vintage_id: int,
    target: str,
    intervention: int = 0,
) -> None:
    with store.connection() as connection, connection:
        connection.execute(
            """
            INSERT INTO curve_vintage (
                vintage_id, product, run_id, run_timestamp, available_at,
                availability_basis, target_datetime, region_id, intervention,
                base_requirement_mw, base_rrp_per_mwh, quality_status
            ) VALUES (?, 'P5', ?, '2026-05-31T23:00:00+10:00',
                      '2026-05-31T23:01:00+10:00', 'LASTCHANGED_PROXY', ?,
                      'NSW1', ?, 9000.0, 50.0, 'INCOMPLETE')
            """,
            (vintage_id, f"run-{vintage_id}", target, intervention),
        )


def test_audit_excludes_selected_midnight_and_includes_final_next_midnight(
    tmp_path: Path,
) -> None:
    store = SQLiteStore(tmp_path / "audit.sqlite3")
    store.initialize()
    _insert_vintage(store, vintage_id=1, target="2026-06-01T00:00:00+10:00")
    _insert_vintage(store, vintage_id=2, target="2026-06-01T00:05:00+10:00")
    _insert_vintage(store, vintage_id=3, target="2026-06-02T00:00:00+10:00")
    _insert_vintage(
        store,
        vintage_id=4,
        target="2026-06-01T10:00:00+10:00",
        intervention=1,
    )

    report = run_delivery_day_audit(store, date(2026, 6, 1))
    metrics = {metric.name: metric for metric in report.metrics}

    assert metrics["delivery targets"].actual == 2
    assert metrics["timing rejects"].actual == 0
