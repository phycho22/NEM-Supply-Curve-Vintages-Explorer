"""Bounded reconciliation of a completed canonical delivery-day build."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from nem_curve_explorer.config import delivery_targets, nem_datetime, to_nem_iso
from nem_curve_explorer.models import CurveQualityStatus, Product
from nem_curve_explorer.storage.sqlite_store import SQLiteStore

JANUARY_AUDIT_DATE = date(2026, 1, 10)


@dataclass(frozen=True, slots=True)
class AuditMetric:
    name: str
    expected: int | str
    actual: int | str
    difference: int | None
    matches: bool
    explanation: str


@dataclass(frozen=True, slots=True)
class AuditReport:
    delivery_date: date
    metrics: tuple[AuditMetric, ...]

    @property
    def matches(self) -> bool:
        return all(metric.matches for metric in self.metrics)

    @property
    def mismatch_count(self) -> int:
        return sum(not metric.matches for metric in self.metrics)


def _exact(name: str, expected: int, actual: int, explanation: str = "") -> AuditMetric:
    difference = actual - expected
    return AuditMetric(
        name=name,
        expected=expected,
        actual=actual,
        difference=difference,
        matches=difference == 0,
        explanation=explanation
        or ("matched" if difference == 0 else "requires source/parser diagnosis"),
    )


_DELIVERY_DAY_SQL = """
WITH day_vintages AS (
  SELECT * FROM curve_vintage
  WHERE region_id = :region AND intervention = 0
    AND target_datetime > :day_start AND target_datetime <= :day_end
),
day_states AS (
  SELECT * FROM asof_state
  WHERE region_id = :region
    AND target_datetime > :day_start AND target_datetime <= :day_end
),
p5_by_target AS (
  SELECT target_datetime, COUNT(*) AS vintage_count
  FROM day_vintages WHERE product = :p5 GROUP BY target_datetime
),
p30_by_target AS (
  SELECT target_datetime, COUNT(*) AS vintage_count
  FROM day_vintages WHERE product = :p30 GROUP BY target_datetime
),
scenario_shape AS (
  SELECT v.vintage_id, v.product,
    SUM(CASE WHEN p.is_base = 0 THEN 1 ELSE 0 END) AS observed,
    COUNT(DISTINCT CASE WHEN p.is_base = 0 THEN p.delta_mw END) AS required_present,
    CASE v.product WHEN :p5 THEN 3 ELSE 7 END AS required
  FROM day_vintages v
  LEFT JOIN curve_point p ON p.vintage_id = v.vintage_id
  GROUP BY v.vintage_id, v.product
),
zero_price_p5 AS (
  SELECT v.vintage_id, v.run_id, v.run_timestamp
  FROM day_vintages v
  JOIN curve_point p ON p.vintage_id = v.vintage_id
  WHERE v.product = :p5 AND ABS(v.base_rrp_per_mwh) > 1e-12
  GROUP BY v.vintage_id, v.run_id, v.run_timestamp
  HAVING SUM(CASE WHEN p.is_base = 0 THEN 1 ELSE 0 END) = 3
    AND COUNT(DISTINCT CASE
        WHEN p.is_base = 0 AND p.delta_mw IN (-200, 200, 350)
        THEN p.delta_mw END) = 3
    AND SUM(CASE WHEN p.is_base = 0 AND ABS(p.scenario_rrp_per_mwh) <= 1e-12
                 THEN 1 ELSE 0 END) = 3
),
zero_price_runs AS (
  SELECT run_id, run_timestamp, COUNT(*) AS zero_curve_count
  FROM zero_price_p5 GROUP BY run_id, run_timestamp
),
duplicate_excess AS (
  SELECT COUNT(*) - 1 AS excess
  FROM day_vintages
  GROUP BY product, run_id, run_timestamp, target_datetime, region_id, intervention
  HAVING COUNT(*) > 1
  UNION ALL
  SELECT COUNT(*) - 1
  FROM curve_point p JOIN day_vintages v USING (vintage_id)
  GROUP BY p.vintage_id, p.scenario_id HAVING COUNT(*) > 1
  UNION ALL
  SELECT COUNT(*) - 1
  FROM curve_point p JOIN day_vintages v USING (vintage_id)
  GROUP BY p.vintage_id, p.delta_mw HAVING COUNT(*) > 1
  UNION ALL
  SELECT COUNT(*) - 1
  FROM curve_point p JOIN day_vintages v USING (vintage_id)
  GROUP BY p.source_point_key HAVING COUNT(*) > 1
)
SELECT
  (SELECT COUNT(DISTINCT target_datetime) FROM day_vintages) AS targets_with_vintages,
  (SELECT COUNT(*) FROM day_vintages WHERE product = :p5) AS p5_vintages,
  (SELECT COUNT(*) FROM p5_by_target) AS p5_targets,
  COALESCE((SELECT MIN(vintage_count) FROM p5_by_target), 0) AS p5_min,
  COALESCE((SELECT MAX(vintage_count) FROM p5_by_target), 0) AS p5_max,
  (SELECT COUNT(*) FROM p5_by_target WHERE vintage_count <> 12) AS p5_outside,
  (SELECT COUNT(*) FROM day_vintages WHERE product = :p30) AS p30_vintages,
  (SELECT COUNT(*) FROM p30_by_target) AS p30_targets,
  COALESCE((SELECT MIN(vintage_count) FROM p30_by_target), 0) AS p30_min,
  COALESCE((SELECT MAX(vintage_count) FROM p30_by_target), 0) AS p30_max,
  (SELECT COUNT(*) FROM p30_by_target WHERE vintage_count < 32 OR vintage_count > 79)
    AS p30_outside,
  (SELECT COUNT(*) FROM p30_by_target
    WHERE substr(target_datetime, 15, 2) NOT IN ('00', '30')
       OR substr(target_datetime, 18, 2) <> '00') AS p30_incompatible,
  (SELECT COUNT(*) FROM curve_point p JOIN day_vintages v USING (vintage_id)
    WHERE p.is_base = 0) AS scenario_points,
  (SELECT COUNT(*) FROM curve_point p JOIN day_vintages v USING (vintage_id)
    WHERE p.is_base = 0 AND v.product = :p5) AS p5_points,
  (SELECT COUNT(*) FROM curve_point p JOIN day_vintages v USING (vintage_id)
    WHERE p.is_base = 0 AND v.product = :p30) AS p30_points,
  COALESCE((SELECT SUM(required - required_present) FROM scenario_shape), 0)
    AS missing_scenarios,
  (SELECT COUNT(*) FROM scenario_shape
    WHERE observed <> required OR required_present <> required) AS scenario_mismatches,
  (SELECT COUNT(*) FROM day_states) AS asof_states,
  (SELECT COUNT(*) FROM day_states WHERE native_target_compatible = 1) AS halfhour_states,
  (SELECT COUNT(*) FROM day_states WHERE native_target_compatible = 0) AS other_states,
  (SELECT COUNT(*) FROM day_vintages
    WHERE product = :p5 AND quality_status <> :valid) AS p5_nonvalid,
  (SELECT COUNT(*) FROM zero_price_p5) AS zero_p5_curves,
  (SELECT COUNT(*) FROM zero_price_runs) AS zero_p5_runs,
  (SELECT COUNT(*) FROM zero_price_runs WHERE zero_curve_count <> 12)
    AS zero_run_shape_violations,
  ((SELECT COUNT(*) FROM zero_price_p5 z JOIN day_vintages v USING (vintage_id)
      WHERE v.quality_status <> :suspicious)
    + (SELECT COUNT(*) FROM day_vintages v
        WHERE v.product = :p5 AND v.quality_status = :suspicious
          AND NOT EXISTS (
            SELECT 1 FROM zero_price_p5 z WHERE z.vintage_id = v.vintage_id)))
    AS zero_quality_mismatches,
  (SELECT COUNT(*) FROM day_vintages WHERE available_at >= target_datetime)
    AS source_at_or_after_target,
  COALESCE((SELECT SUM(excess) FROM duplicate_excess), 0) AS native_duplicates,
  (SELECT COUNT(*) FROM (
    SELECT product, target_datetime, available_at
    FROM day_vintages
    GROUP BY product, target_datetime, available_at
    HAVING COUNT(*) > 1)) AS ambiguous_availability_groups,
  (SELECT COUNT(*) FROM day_states state
    JOIN curve_vintage cv
      ON cv.vintage_id IN (state.latest_p5_vintage_id, state.latest_p30_vintage_id)
    WHERE cv.available_at >= state.as_of_datetime
       OR cv.available_at >= state.target_datetime) AS timing_rejects,
  (SELECT COUNT(*) FROM day_states state
    WHERE EXISTS (
      SELECT 1 FROM day_vintages newer
      LEFT JOIN day_vintages selected ON selected.vintage_id = state.latest_p5_vintage_id
      WHERE newer.product = :p5 AND newer.target_datetime = state.target_datetime
        AND newer.available_at < state.as_of_datetime
        AND newer.available_at < state.target_datetime
        AND (selected.vintage_id IS NULL OR newer.available_at > selected.available_at))
    OR (state.native_target_compatible = 1 AND EXISTS (
      SELECT 1 FROM day_vintages newer
      LEFT JOIN day_vintages selected ON selected.vintage_id = state.latest_p30_vintage_id
      WHERE newer.product = :p30 AND newer.target_datetime = state.target_datetime
        AND newer.available_at < state.as_of_datetime
        AND newer.available_at < state.target_datetime
        AND (selected.vintage_id IS NULL OR newer.available_at > selected.available_at))))
    AS latest_selection_rejects
"""


def run_delivery_day_audit(
    store: SQLiteStore,
    delivery_date: date,
    *,
    region_id: str = "NSW1",
) -> AuditReport:
    """Query bounded canonical rows; expectations never influence stored data."""
    parameters = {
        "region": region_id,
        "day_start": to_nem_iso(nem_datetime(delivery_date)),
        "day_end": to_nem_iso(nem_datetime(delivery_date + timedelta(days=1))),
        "p5": Product.P5.value,
        "p30": Product.P30.value,
        "valid": CurveQualityStatus.VALID.value,
        "suspicious": CurveQualityStatus.SUSPICIOUS.value,
    }
    with store.connection(read_only=True) as connection:
        values = connection.execute(_DELIVERY_DAY_SQL, parameters).fetchone()
        actual_p5_targets = {
            str(row[0])
            for row in connection.execute(
                """
                SELECT DISTINCT target_datetime FROM curve_vintage
                WHERE region_id = :region AND intervention = 0 AND product = :p5
                  AND target_datetime > :day_start AND target_datetime <= :day_end
                """,
                parameters,
            ).fetchall()
        }
    if values is None:
        raise RuntimeError("delivery-day audit query returned no result")
    if delivery_date != JANUARY_AUDIT_DATE or region_id != "NSW1":
        metrics = [
            _exact(
                "delivery targets",
                288,
                int(values["targets_with_vintages"]),
                "Every target should have at least one native vintage after a full build",
            ),
            _exact("timing rejects", 0, int(values["timing_rejects"])),
        ]
        if region_id != "NSW1":
            metrics.extend(
                (
                    _exact(
                        "incompatible native P30 targets",
                        0,
                        int(values["p30_incompatible"]),
                    ),
                    _exact(
                        "missing own-shock scenarios",
                        0,
                        int(values["missing_scenarios"]),
                    ),
                    _exact(
                        "native scenario-set mismatches",
                        0,
                        int(values["scenario_mismatches"]),
                    ),
                    _exact(
                        "stored native duplicate rows",
                        0,
                        int(values["native_duplicates"]),
                    ),
                    _exact(
                        "ambiguous availability groups",
                        0,
                        int(values["ambiguous_availability_groups"]),
                    ),
                    _exact(
                        "source timestamps at/after target",
                        0,
                        int(values["source_at_or_after_target"]),
                    ),
                    _exact(
                        "latest-selection rejects",
                        0,
                        int(values["latest_selection_rejects"]),
                    ),
                )
            )
        return AuditReport(
            delivery_date=delivery_date,
            metrics=tuple(metrics),
        )

    expected_targets = {to_nem_iso(target) for target in delivery_targets(delivery_date)}
    grid_mismatches = len(expected_targets.symmetric_difference(actual_p5_targets))
    metrics = (
        _exact("NSW1 five-minute targets", 288, int(values["targets_with_vintages"])),
        _exact("P5 target-vintage combinations", 3456, int(values["p5_vintages"])),
        _exact("P5 native targets", 288, int(values["p5_targets"])),
        _exact("P5 minimum vintages per target", 12, int(values["p5_min"])),
        _exact("P5 maximum vintages per target", 12, int(values["p5_max"])),
        _exact("P5 targets outside 12 vintages", 0, int(values["p5_outside"])),
        _exact("P5 delivery-grid mismatches", 0, grid_mismatches),
        _exact("P30 target-vintage combinations", 2664, int(values["p30_vintages"])),
        _exact("native half-hour P30 targets", 48, int(values["p30_targets"])),
        _exact("P30 minimum vintages per target", 32, int(values["p30_min"])),
        _exact("P30 maximum vintages per target", 79, int(values["p30_max"])),
        _exact("P30 targets outside 32-79 vintages", 0, int(values["p30_outside"])),
        _exact("incompatible native P30 targets", 0, int(values["p30_incompatible"])),
        _exact("NSW own-shock scenario points", 29016, int(values["scenario_points"])),
        _exact("P5 own-shock points", 10368, int(values["p5_points"])),
        _exact("P30 own-shock points", 18648, int(values["p30_points"])),
        _exact("missing own-shock scenarios", 0, int(values["missing_scenarios"])),
        _exact("native scenario-set mismatches", 0, int(values["scenario_mismatches"])),
        _exact("five-minute as-of states", 18728, int(values["asof_states"])),
        _exact("half-hour-target as-of states", 15848, int(values["halfhour_states"])),
        _exact("other-target as-of states", 2880, int(values["other_states"])),
        _exact("P5 non-valid native curves", 96, int(values["p5_nonvalid"])),
        _exact("zero-price P5 curves", 96, int(values["zero_p5_curves"])),
        _exact("distinct zero-price P5 runs", 8, int(values["zero_p5_runs"])),
        _exact(
            "zero-price runs outside 12 curves",
            0,
            int(values["zero_run_shape_violations"]),
        ),
        _exact(
            "zero-price quality-status mismatches",
            0,
            int(values["zero_quality_mismatches"]),
        ),
        _exact("stored native duplicate rows", 0, int(values["native_duplicates"])),
        _exact(
            "ambiguous availability groups",
            0,
            int(values["ambiguous_availability_groups"]),
        ),
        _exact("source timestamps at/after target", 0, int(values["source_at_or_after_target"])),
        _exact("strict timing rejects", 0, int(values["timing_rejects"])),
        _exact("latest-selection rejects", 0, int(values["latest_selection_rejects"])),
    )
    return AuditReport(delivery_date=delivery_date, metrics=metrics)
