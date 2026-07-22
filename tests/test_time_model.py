"""Fixed NEM-clock tests that never consult the host operating-system timezone."""

from datetime import date, datetime, timedelta, timezone

import pytest

from nem_curve_explorer.config import (
    NEM_TIMEZONE,
    NEM_TIMEZONE_LABEL,
    ensure_nem_datetime,
    nem_datetime,
    parse_nem_datetime,
    to_nem_iso,
)


def test_nem_clock_is_fixed_utc_plus_ten_in_summer_and_winter() -> None:
    january = nem_datetime(date(2026, 1, 10))
    july = nem_datetime(date(2026, 7, 10))

    assert january.utcoffset() == timedelta(hours=10)
    assert july.utcoffset() == timedelta(hours=10)
    assert january.tzname() == "AEST"
    assert july.tzname() == "AEST"
    assert NEM_TIMEZONE_LABEL == "NEM time (fixed AEST / UTC+10)"


def test_naive_text_is_interpreted_as_nem_wall_time_not_machine_local_time() -> None:
    parsed = parse_nem_datetime("2026-01-10 12:30:00")

    assert parsed == datetime(2026, 1, 10, 12, 30, tzinfo=NEM_TIMEZONE)
    assert parsed.utcoffset() == timedelta(hours=10)


def test_aest_suffix_and_explicit_offsets_are_normalised_to_fixed_nem_time() -> None:
    aest = parse_nem_datetime("2026-01-10 12:30:00 AEST")
    daylight_offset = parse_nem_datetime("2026-01-10T12:30:00+11:00")
    utc = parse_nem_datetime("2026-01-10T02:30:00Z")

    assert aest == datetime(2026, 1, 10, 12, 30, tzinfo=NEM_TIMEZONE)
    assert daylight_offset == datetime(2026, 1, 10, 11, 30, tzinfo=NEM_TIMEZONE)
    assert utc == aest
    assert daylight_offset.utcoffset() == timedelta(hours=10)


def test_aware_values_are_normalised_and_naive_values_are_rejected() -> None:
    plus_eleven = timezone(timedelta(hours=11))
    normalised = ensure_nem_datetime(
        datetime(2026, 1, 10, 12, 30, tzinfo=plus_eleven), name="source"
    )

    assert normalised == datetime(2026, 1, 10, 11, 30, tzinfo=NEM_TIMEZONE)
    with pytest.raises(ValueError, match="source must be timezone-aware NEM time"):
        ensure_nem_datetime(datetime(2026, 1, 10, 12, 30), name="source")


def test_database_timestamp_text_is_unambiguous_nem_iso() -> None:
    value = datetime(
        2026,
        1,
        10,
        12,
        30,
        45,
        123456,
        tzinfo=timezone(timedelta(hours=11)),
    )

    assert to_nem_iso(value) == "2026-01-10T11:30:45+10:00"


@pytest.mark.parametrize("value", ["", "not-a-time", "2026-13-10 12:30"])
def test_invalid_datetime_text_fails_explicitly(value: str) -> None:
    with pytest.raises(ValueError, match="Invalid NEM datetime"):
        parse_nem_datetime(value)
