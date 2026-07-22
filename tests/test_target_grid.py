"""Delivery target-grid and exact P30-compatibility tests."""

from datetime import date, timedelta
from itertools import pairwise

from nem_curve_explorer.config import (
    NEM_TIMEZONE,
    delivery_targets,
    is_native_p30_target,
    nem_datetime,
    parse_nem_datetime,
    target_label,
)

DELIVERY_DATE = date(2026, 1, 10)


def test_delivery_grid_has_all_288_strict_interval_endings() -> None:
    targets = delivery_targets(DELIVERY_DATE)
    day_start = nem_datetime(DELIVERY_DATE)
    next_midnight = nem_datetime(date(2026, 1, 11))

    assert isinstance(targets, tuple)
    assert len(targets) == 288
    assert len(set(targets)) == 288
    assert targets[0] == parse_nem_datetime("2026-01-10 00:05")
    assert targets[-1] == next_midnight
    assert all(day_start < target <= next_midnight for target in targets)
    assert all(target.tzinfo is NEM_TIMEZONE for target in targets)
    assert all(right - left == timedelta(minutes=5) for left, right in pairwise(targets))


def test_exactly_48_targets_are_native_half_hour_targets() -> None:
    compatible = tuple(
        target for target in delivery_targets(DELIVERY_DATE) if is_native_p30_target(target)
    )

    assert len(compatible) == 48
    assert compatible[0] == parse_nem_datetime("2026-01-10 00:30")
    assert compatible[1] == parse_nem_datetime("2026-01-10 01:00")
    assert compatible[-1] == parse_nem_datetime("2026-01-11 00:00")


def test_p30_compatibility_requires_an_exact_zero_second_half_hour() -> None:
    assert is_native_p30_target(parse_nem_datetime("2026-01-10 12:30:00"))
    assert is_native_p30_target(parse_nem_datetime("2026-01-10 13:00:00"))
    assert not is_native_p30_target(parse_nem_datetime("2026-01-10 12:35:00"))
    assert not is_native_p30_target(parse_nem_datetime("2026-01-10 12:30:01"))
    assert not is_native_p30_target(parse_nem_datetime("2026-01-10 12:30:00.000001"))


def test_final_interval_label_cannot_be_confused_with_day_start() -> None:
    first = delivery_targets(DELIVERY_DATE)[0]
    final = delivery_targets(DELIVERY_DATE)[-1]

    assert target_label(first, DELIVERY_DATE) == "00:05"
    assert target_label(final, DELIVERY_DATE) == "2026-01-11 00:00 (final interval)"
