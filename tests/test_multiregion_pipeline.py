from __future__ import annotations

from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path

import pytest

from nem_curve_explorer.aemo.scenario_map import select_effective_offsets
from nem_curve_explorer.config import parse_nem_datetime
from nem_curve_explorer.curves.composite import calculate_composite
from nem_curve_explorer.curves.native import (
    BaseRegionalRecord,
    SensitivityPriceRecord,
    construct_native_curve,
)
from nem_curve_explorer.curves.service import _is_complete
from nem_curve_explorer.models import (
    AvailabilityBasis,
    CurveQualityStatus,
    FusionStatus,
    Product,
    ScenarioOffset,
)
from nem_curve_explorer.pipeline.audit import run_delivery_day_audit
from nem_curve_explorer.pipeline.build_day import _manifest_stem, _mapping_for_run
from nem_curve_explorer.storage.sqlite_store import SQLiteStore

AT = parse_nem_datetime("2026-01-10 12:00")
EFFECTIVE_FROM = parse_nem_datetime("2026-01-01 00:00")
TARGET = parse_nem_datetime("2026-01-10 12:30")

REGIONAL_SHOCKS = {
    "NSW1": {
        Product.P5: (-200.0, 200.0, 350.0),
        Product.P30: (-500.0, -200.0, -100.0, 100.0, 200.0, 500.0, 1000.0),
    },
    "QLD1": {
        Product.P5: (-150.0, 150.0, 300.0),
        Product.P30: (-500.0, -200.0, -100.0, 100.0, 200.0, 500.0, 1000.0),
    },
    "VIC1": {
        Product.P5: (-150.0, 150.0, 300.0),
        Product.P30: (-500.0, -200.0, -100.0, 100.0, 200.0, 500.0, 1000.0),
    },
    "SA1": {
        Product.P5: (-100.0, 100.0, 200.0),
        Product.P30: (-200.0, -100.0, -50.0, 50.0, 100.0, 200.0, 500.0),
    },
    "TAS1": {
        Product.P5: (-50.0, 50.0, 100.0),
        Product.P30: (-150.0, -100.0, -50.0, 50.0, 100.0, 150.0, 300.0),
    },
}


def _offsets(product: Product) -> tuple[ScenarioOffset, ...]:
    rows: list[ScenarioOffset] = []
    row_number = 1
    for region_id, products in REGIONAL_SHOCKS.items():
        for index, shock in enumerate(products[product], start=1):
            rows.append(
                ScenarioOffset(
                    product=product,
                    effective_version=f"{product.value}-v1",
                    effective_from=EFFECTIVE_FROM,
                    effective_to=None,
                    scenario_id=f"{region_id}-{index}",
                    region_id=region_id,
                    delta_mw=shock,
                    source_id=1,
                    source_member="mapping.csv",
                    source_row=row_number,
                )
            )
            row_number += 1
    rows.extend(
        (
            ScenarioOffset(
                product=product,
                effective_version=f"{product.value}-v1",
                effective_from=EFFECTIVE_FROM,
                effective_to=None,
                scenario_id="MULTI-REGION",
                region_id="NSW1",
                delta_mw=10.0,
                source_id=1,
                source_member="mapping.csv",
                source_row=row_number,
            ),
            ScenarioOffset(
                product=product,
                effective_version=f"{product.value}-v1",
                effective_from=EFFECTIVE_FROM,
                effective_to=None,
                scenario_id="MULTI-REGION",
                region_id="QLD1",
                delta_mw=-10.0,
                source_id=1,
                source_member="mapping.csv",
                source_row=row_number + 1,
            ),
        )
    )
    return tuple(rows)


@pytest.mark.parametrize("region_id", tuple(REGIONAL_SHOCKS))
@pytest.mark.parametrize("product", (Product.P5, Product.P30))
def test_effective_own_demand_mapping_is_region_specific(
    region_id: str,
    product: Product,
) -> None:
    rows = _offsets(product)

    selected = select_effective_offsets(
        rows,
        product=product,
        at=AT,
        effective_version=f"{product.value}-v1",
        region_id=region_id,
    )
    built_mapping = _mapping_for_run(rows, product, AT, region_id)

    assert tuple(item.delta_mw for item in selected) == REGIONAL_SHOCKS[region_id][product]
    assert set(built_mapping.values()) == set(REGIONAL_SHOCKS[region_id][product])
    assert "MULTI-REGION" not in built_mapping


def _native_curve(region_id: str, product: Product):
    shocks = REGIONAL_SHOCKS[region_id][product]
    scenario_shocks = {str(index): shock for index, shock in enumerate(shocks, start=1)}
    available_at = TARGET - timedelta(minutes=10)
    base = BaseRegionalRecord(
        product=product,
        run_id=f"{product.value}-RUN",
        run_timestamp=available_at - timedelta(minutes=5),
        target_datetime=TARGET,
        region_id=region_id,
        intervention=0,
        total_demand_mw=8000.0,
        dispatchable_load_mw=10.0,
        base_rrp_per_mwh=50.0,
        source_id=1,
        source_member="base.csv",
        source_row=1,
    )
    sensitivity_rows = tuple(
        SensitivityPriceRecord(
            product=product,
            run_id=base.run_id,
            run_timestamp=base.run_timestamp,
            target_datetime=TARGET,
            region_id=region_id,
            intervention=0,
            scenario_id=scenario_id,
            mapping_version=f"{product.value}-v1",
            scenario_rrp_per_mwh=50.0 + shock / 10.0,
            available_at=available_at,
            availability_basis=(
                AvailabilityBasis.LASTCHANGED_PROXY
                if product is Product.P5
                else AvailabilityBasis.ARCHIVE_FILENAME_TIMESTAMP
            ),
            source_id=2,
            source_member="sensitivity.csv",
            source_row=index,
            source_column=f"RRP{scenario_id}",
        )
        for index, (scenario_id, shock) in enumerate(scenario_shocks.items(), start=1)
    )
    return construct_native_curve(
        vintage_id=None,
        base=base,
        sensitivities=sensitivity_rows,
        scenario_shocks=scenario_shocks,
    )


@pytest.mark.parametrize("region_id", ("QLD1", "SA1", "TAS1"))
@pytest.mark.parametrize("product", (Product.P5, Product.P30))
def test_native_completeness_uses_the_effective_regional_mapping(
    region_id: str,
    product: Product,
) -> None:
    curve = _native_curve(region_id, product)

    assert curve.quality_status is CurveQualityStatus.VALID
    assert _is_complete(curve)
    assert {point.shock_mw for point in curve.points if not point.is_base} == set(
        REGIONAL_SHOCKS[region_id][product]
    )


def test_non_nsw_raw_curves_remain_valid_but_composite_is_not_generalized() -> None:
    p5 = replace(_native_curve("QLD1", Product.P5), vintage_id=101)
    p30 = replace(_native_curve("QLD1", Product.P30), vintage_id=102)

    calculation = calculate_composite(
        p5,
        p30,
        target_datetime=TARGET,
        as_of_datetime=TARGET - timedelta(seconds=1),
    )

    assert p5.quality_status is CurveQualityStatus.VALID
    assert p30.quality_status is CurveQualityStatus.VALID
    assert calculation.curve.status is FusionStatus.CASE_ALIGNMENT_INVALID
    assert calculation.curve.points == ()
    assert calculation.curve.failure_reason is not None
    assert "defined only for NSW1" in calculation.curve.failure_reason
    assert "QLD1 raw curves remain available" in calculation.curve.failure_reason


def test_region_specific_manifest_names_preserve_legacy_nsw_name() -> None:
    day = date(2026, 1, 10)

    assert _manifest_stem(day, "NSW1") == "2026-01-10"
    assert _manifest_stem(day, "QLD1") == "2026-01-10.QLD1"
    assert _manifest_stem(day, "VIC1") == "2026-01-10.VIC1"
    assert _manifest_stem(day, "SA1") == "2026-01-10.SA1"
    assert _manifest_stem(day, "TAS1") == "2026-01-10.TAS1"


def test_january_exact_nsw_expectations_are_not_applied_to_other_regions(
    tmp_path: Path,
) -> None:
    store = SQLiteStore(tmp_path / "curves.sqlite3")
    store.initialize()

    report = run_delivery_day_audit(store, date(2026, 1, 10), region_id="QLD1")
    names = {metric.name for metric in report.metrics}

    assert "NSW1 five-minute targets" not in names
    assert "NSW own-shock scenario points" not in names
    assert "delivery targets" in names
    assert "latest-selection rejects" in names
