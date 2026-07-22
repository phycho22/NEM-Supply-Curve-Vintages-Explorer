"""Effective scenario-map selection for one region's own-demand curve axis."""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime
from math import isclose

from nem_curve_explorer.config import ensure_nem_datetime
from nem_curve_explorer.models import Product, ScenarioOffset

JANUARY_2026_P5_EXPECTED = {"1": 200.0, "2": -200.0, "3": 350.0}
JANUARY_2026_P30_EXPECTED = {
    "1": 100.0,
    "2": -100.0,
    "3": 200.0,
    "4": -200.0,
    "5": 500.0,
    "6": -500.0,
    "7": 1000.0,
}


class ScenarioMappingError(ValueError):
    """Raised when a source row cannot be joined to one unambiguous map."""


def _is_effective(offset: ScenarioOffset, at: datetime) -> bool:
    if offset.effective_from is not None and ensure_nem_datetime(offset.effective_from) > at:
        return False
    return offset.effective_to is None or ensure_nem_datetime(offset.effective_to) > at


def select_effective_offsets(
    offsets: tuple[ScenarioOffset, ...],
    *,
    product: Product,
    at: datetime,
    effective_version: str,
    region_id: str = "NSW1",
) -> tuple[ScenarioOffset, ...]:
    """Select one explicit mapping version and single-region demand scenarios.

    The sensitivity record's mapping version is mandatory: date proximity is
    never used to guess between versions. A scenario with a non-zero component
    in any other region is a multi-region case and stays outside the selected
    region's own-demand axis.
    """
    at = ensure_nem_datetime(at, name="mapping selection timestamp")
    available_versions = {
        row.effective_version
        for row in offsets
        if row.product is product and _is_effective(row, at)
    }
    if effective_version not in available_versions:
        versions = ", ".join(sorted(available_versions)) or "none"
        raise ScenarioMappingError(
            f"Mapping version {effective_version!r} is not effective for {product} at {at}; "
            f"effective versions: {versions}"
        )
    effective_rows = tuple(
        row
        for row in offsets
        if row.product is product
        and row.effective_version == effective_version
        and _is_effective(row, at)
    )
    nonzero_regions: dict[str, set[str]] = defaultdict(set)
    for row in effective_rows:
        if not isclose(row.delta_mw, 0.0, abs_tol=1e-12):
            nonzero_regions[row.scenario_id].add(row.region_id)
    own_demand_scenarios = {
        scenario_id for scenario_id, regions in nonzero_regions.items() if regions == {region_id}
    }
    selected = tuple(
        row
        for row in effective_rows
        if row.scenario_id in own_demand_scenarios
        and row.region_id == region_id
        and not isclose(row.delta_mw, 0.0, abs_tol=1e-12)
    )
    by_scenario: dict[str, list[ScenarioOffset]] = defaultdict(list)
    for row in selected:
        by_scenario[row.scenario_id].append(row)
    conflicts = [scenario for scenario, rows in by_scenario.items() if len(rows) != 1]
    if conflicts:
        raise ScenarioMappingError(
            f"Scenario mapping has duplicate/conflicting {region_id} components for: "
            + ", ".join(sorted(conflicts))
        )
    return tuple(sorted(selected, key=lambda row: (row.delta_mw, row.scenario_id)))


def mapping_by_scenario(offsets: tuple[ScenarioOffset, ...]) -> dict[str, float]:
    """Convert an already validated selected mapping into a lookup."""
    result: dict[str, float] = {}
    for offset in offsets:
        if offset.scenario_id in result:
            raise ScenarioMappingError(f"Duplicate scenario ID {offset.scenario_id!r}")
        result[offset.scenario_id] = offset.delta_mw
    return result
