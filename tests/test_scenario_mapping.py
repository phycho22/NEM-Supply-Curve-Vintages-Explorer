"""Effective scenario mappings are versioned source data, never fixed join guesses."""

from datetime import datetime

import pytest

from nem_curve_explorer.aemo.scenario_map import (
    JANUARY_2026_P5_EXPECTED,
    JANUARY_2026_P30_EXPECTED,
    ScenarioMappingError,
    mapping_by_scenario,
    select_effective_offsets,
)
from nem_curve_explorer.config import parse_nem_datetime
from nem_curve_explorer.models import Product, ScenarioOffset

AT = parse_nem_datetime("2026-01-10 12:00")
EFFECTIVE_FROM = parse_nem_datetime("2026-01-01 00:00")


def offset(
    product: Product,
    version: str,
    scenario: str,
    delta: float,
    *,
    region: str = "NSW1",
    effective_from: datetime | None = EFFECTIVE_FROM,
    effective_to: datetime | None = None,
    row: int = 1,
) -> ScenarioOffset:
    return ScenarioOffset(
        product=product,
        effective_version=version,
        effective_from=effective_from,
        effective_to=effective_to,
        scenario_id=scenario,
        region_id=region,
        delta_mw=delta,
        source_id=11,
        source_member="scenario.csv",
        source_row=row,
    )


def test_january_p5_mapping_is_selected_by_explicit_version_and_sorted_by_shock() -> None:
    rows = tuple(
        offset(Product.P5, "P5_JAN_2026", scenario, delta, row=index)
        for index, (scenario, delta) in enumerate(JANUARY_2026_P5_EXPECTED.items(), start=1)
    )

    selected = select_effective_offsets(
        rows, product=Product.P5, at=AT, effective_version="P5_JAN_2026"
    )

    assert mapping_by_scenario(selected) == {"2": -200.0, "1": 200.0, "3": 350.0}
    assert tuple(item.delta_mw for item in selected) == (-200.0, 200.0, 350.0)


def test_january_p30_mapping_is_selected_and_sorted_by_shock_not_scenario_id() -> None:
    rows = tuple(
        offset(Product.P30, "P30_JAN_2026", scenario, delta, row=index)
        for index, (scenario, delta) in enumerate(JANUARY_2026_P30_EXPECTED.items(), start=1)
    )

    selected = select_effective_offsets(
        rows, product=Product.P30, at=AT, effective_version="P30_JAN_2026"
    )

    assert mapping_by_scenario(selected) == {
        "6": -500.0,
        "4": -200.0,
        "2": -100.0,
        "1": 100.0,
        "3": 200.0,
        "5": 500.0,
        "7": 1000.0,
    }
    assert tuple(item.scenario_id for item in selected) == ("6", "4", "2", "1", "3", "5", "7")


def test_other_region_multi_region_components_and_zero_shocks_are_not_on_nsw_axis() -> None:
    rows = (
        offset(Product.P30, "v1", "1", 100.0),
        offset(Product.P30, "v1", "1", -50.0, region="QLD1", row=2),
        offset(Product.P30, "v1", "8", 0.0, row=3),
        offset(Product.P30, "v1", "9", 300.0, region="VIC1", row=4),
        offset(Product.P30, "v1", "10", 75.0, row=5),
    )

    selected = select_effective_offsets(rows, product=Product.P30, at=AT, effective_version="v1")

    assert [(item.scenario_id, item.region_id, item.delta_mw) for item in selected] == [
        ("10", "NSW1", 75.0)
    ]


def test_effective_boundaries_are_start_inclusive_and_end_exclusive() -> None:
    ending_at_selection = offset(
        Product.P5,
        "old",
        "1",
        999.0,
        effective_from=parse_nem_datetime("2025-01-01 00:00"),
        effective_to=AT,
    )
    starting_at_selection = offset(Product.P5, "current", "1", 200.0, effective_from=AT, row=2)

    current = select_effective_offsets(
        (ending_at_selection, starting_at_selection),
        product=Product.P5,
        at=AT,
        effective_version="current",
    )

    assert tuple(item.delta_mw for item in current) == (200.0,)
    with pytest.raises(ScenarioMappingError, match="Mapping version 'old' is not effective"):
        select_effective_offsets(
            (ending_at_selection, starting_at_selection),
            product=Product.P5,
            at=AT,
            effective_version="old",
        )


def test_missing_or_wrong_mapping_version_is_never_selected_by_date_proximity() -> None:
    rows = (offset(Product.P5, "declared-v2", "1", 200.0),)

    with pytest.raises(ScenarioMappingError, match="requested-v1"):
        select_effective_offsets(
            rows,
            product=Product.P5,
            at=AT,
            effective_version="requested-v1",
        )


def test_conflicting_nsw_components_for_one_scenario_are_rejected() -> None:
    rows = (
        offset(Product.P5, "v1", "1", 200.0),
        offset(Product.P5, "v1", "1", 201.0, row=2),
    )

    with pytest.raises(ScenarioMappingError, match=r"duplicate/conflicting.*1"):
        select_effective_offsets(rows, product=Product.P5, at=AT, effective_version="v1")


def test_mapping_lookup_rejects_duplicate_scenario_ids() -> None:
    selected = (
        offset(Product.P30, "v1", "1", 100.0),
        offset(Product.P30, "v1", "1", -100.0, row=2),
    )

    with pytest.raises(ScenarioMappingError, match="Duplicate scenario ID '1'"):
        mapping_by_scenario(selected)
