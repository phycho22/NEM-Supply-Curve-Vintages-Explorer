from __future__ import annotations

from dataclasses import fields

import pytest

from nem_curve_explorer.config import parse_nem_datetime
from nem_curve_explorer.models import CurveAvailabilityStatus, Product
from nem_curve_explorer.pipeline.asof_state import (
    AmbiguousSourceError,
    AsofReference,
    VintageAvailability,
    build_asof_references,
    decision_states,
    first_bucket_end_strictly_after,
    select_latest_eligible,
)


def _vintage(
    vintage_id: int,
    product: Product,
    available_at: str,
    *,
    target: str = "2026-01-10 12:30",
    natural_key: str | None = None,
    fingerprint: str | None = None,
) -> VintageAvailability:
    return VintageAvailability(
        vintage_id=vintage_id,
        product=product,
        target_datetime=parse_nem_datetime(target),
        available_at=parse_nem_datetime(available_at),
        natural_key=natural_key or f"{product.value}-run-{vintage_id}",
        content_fingerprint=fingerprint or f"content-{vintage_id}",
    )


def test_bucket_end_convention_is_strict_and_appends_final_information_state() -> None:
    target = parse_nem_datetime("2026-01-10 12:30")

    assert first_bucket_end_strictly_after(
        parse_nem_datetime("2026-01-10 11:35:00")
    ) == parse_nem_datetime("2026-01-10 11:40:00")
    assert first_bucket_end_strictly_after(
        parse_nem_datetime("2026-01-10 11:39:59")
    ) == parse_nem_datetime("2026-01-10 11:40:00")
    assert decision_states(parse_nem_datetime("2026-01-10 12:12:42"), target) == (
        parse_nem_datetime("2026-01-10 12:15:00"),
        parse_nem_datetime("2026-01-10 12:20:00"),
        parse_nem_datetime("2026-01-10 12:25:00"),
        parse_nem_datetime("2026-01-10 12:29:59"),
    )
    assert decision_states(parse_nem_datetime("2026-01-10 12:29:59"), target) == ()
    assert decision_states(target, target) == ()


def test_selection_enforces_both_strict_inequalities_and_uses_latest_eligible() -> None:
    target = parse_nem_datetime("2026-01-10 12:30")
    vintages = (
        _vintage(1, Product.P5, "2026-01-10 11:50"),
        _vintage(2, Product.P5, "2026-01-10 12:00"),
        _vintage(3, Product.P5, "2026-01-10 12:10"),
        _vintage(4, Product.P5, "2026-01-10 12:30"),
        _vintage(5, Product.P30, "2026-01-10 11:59"),
        _vintage(6, Product.P5, "2026-01-10 11:55", target="2026-01-10 12:35"),
    )

    # Equality with the selected decision state is ineligible.
    assert (
        select_latest_eligible(
            vintages,
            product=Product.P5,
            target_datetime=target,
            as_of_datetime=parse_nem_datetime("2026-01-10 12:00"),
        ).vintage_id
        == 1
    )
    # The next second admits that publication, but neither later nor at-target data.
    assert (
        select_latest_eligible(
            vintages,
            product=Product.P5,
            target_datetime=target,
            as_of_datetime=parse_nem_datetime("2026-01-10 12:00:01"),
        ).vintage_id
        == 2
    )
    assert (
        select_latest_eligible(
            vintages,
            product=Product.P5,
            target_datetime=target,
            as_of_datetime=parse_nem_datetime("2026-01-10 12:29:59"),
        ).vintage_id
        == 3
    )
    with pytest.raises(ValueError, match="strictly before target"):
        select_latest_eligible(
            vintages,
            product=Product.P5,
            target_datetime=target,
            as_of_datetime=target,
        )


def test_selection_rejects_conflicting_or_equally_latest_sources() -> None:
    target = parse_nem_datetime("2026-01-10 12:30")
    conflicting_same_key = (
        _vintage(
            10,
            Product.P5,
            "2026-01-10 12:00",
            natural_key="same-run",
            fingerprint="first-bytes",
        ),
        _vintage(
            11,
            Product.P5,
            "2026-01-10 12:00",
            natural_key="same-run",
            fingerprint="different-bytes",
        ),
    )
    with pytest.raises(AmbiguousSourceError, match="Conflicting equally available"):
        select_latest_eligible(
            conflicting_same_key,
            product=Product.P5,
            target_datetime=target,
            as_of_datetime=parse_nem_datetime("2026-01-10 12:05"),
        )

    different_runs_same_time = (
        _vintage(20, Product.P30, "2026-01-10 12:00"),
        _vintage(21, Product.P30, "2026-01-10 12:00"),
    )
    with pytest.raises(AmbiguousSourceError, match="share latest availability"):
        select_latest_eligible(
            different_runs_same_time,
            product=Product.P30,
            target_datetime=target,
            as_of_datetime=parse_nem_datetime("2026-01-10 12:05"),
        )


def test_asof_references_reuse_one_p30_vintage_and_never_embed_native_points() -> None:
    target = parse_nem_datetime("2026-01-10 12:30")
    p30 = (_vintage(30, Product.P30, "2026-01-10 12:12:42"),)
    p5 = (
        _vintage(40, Product.P5, "2026-01-10 12:19:15"),
        _vintage(41, Product.P5, "2026-01-10 12:24:20"),
    )

    references = build_asof_references(target, p5, p30)

    assert tuple(item.as_of_datetime for item in references) == (
        parse_nem_datetime("2026-01-10 12:15"),
        parse_nem_datetime("2026-01-10 12:20"),
        parse_nem_datetime("2026-01-10 12:25"),
        parse_nem_datetime("2026-01-10 12:29:59"),
    )
    assert tuple(item.p30_vintage_id for item in references) == (30, 30, 30, 30)
    assert tuple(item.p5_vintage_id for item in references) == (None, 40, 41, 41)
    assert references[0].availability_status is CurveAvailabilityStatus.P5_NOT_YET_AVAILABLE
    assert all(
        item.availability_status is CurveAvailabilityStatus.AVAILABLE for item in references[1:]
    )
    # Decision rows are references only. Native points remain stored once on their vintage.
    assert {field.name for field in fields(AsofReference)} == {
        "target_datetime",
        "as_of_datetime",
        "p5_vintage_id",
        "p30_vintage_id",
        "native_p30_compatible",
        "availability_status",
    }


def test_non_half_hour_target_never_attaches_p30() -> None:
    target = parse_nem_datetime("2026-01-10 12:35")
    references = build_asof_references(
        target,
        (_vintage(50, Product.P5, "2026-01-10 12:27", target="2026-01-10 12:35"),),
        (_vintage(51, Product.P30, "2026-01-10 12:20", target="2026-01-10 12:35"),),
    )

    assert references
    assert all(not item.native_p30_compatible for item in references)
    assert all(item.p30_vintage_id is None for item in references)
