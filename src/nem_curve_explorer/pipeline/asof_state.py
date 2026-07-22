"""Pure five-minute decision-state construction and strict source selection."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from nem_curve_explorer.config import ensure_nem_datetime, is_native_p30_target
from nem_curve_explorer.models import CurveAvailabilityStatus, Product


class AmbiguousSourceError(ValueError):
    """Raised when equally available records disagree and ordering cannot decide."""


@dataclass(frozen=True, slots=True)
class VintageAvailability:
    vintage_id: int
    product: Product
    target_datetime: datetime
    available_at: datetime
    natural_key: str
    content_fingerprint: str


@dataclass(frozen=True, slots=True)
class AsofReference:
    target_datetime: datetime
    as_of_datetime: datetime
    p5_vintage_id: int | None
    p30_vintage_id: int | None
    native_p30_compatible: bool
    availability_status: CurveAvailabilityStatus


def first_bucket_end_strictly_after(value: datetime) -> datetime:
    """Return the next wall-clock five-minute bucket end on fixed NEM time."""
    value = ensure_nem_datetime(value, name="source availability")
    floor = value.replace(second=0, microsecond=0)
    elapsed = floor.minute % 5
    bucket_floor = floor - timedelta(minutes=elapsed)
    return bucket_floor + timedelta(minutes=5)


def decision_states(
    earliest_available_at: datetime, target_datetime: datetime
) -> tuple[datetime, ...]:
    """Build report-style bucket-end states and one final pre-target state.

    The first regular state is the first five-minute bucket end strictly after
    the earliest retained source. Regular states remain strictly before the
    target. `target - 1 second` is appended when it is later than the earliest
    source and is not already a regular state, representing the final
    information set without weakening `as_of < target`.
    """
    earliest = ensure_nem_datetime(earliest_available_at, name="earliest availability")
    target = ensure_nem_datetime(target_datetime, name="target")
    if earliest >= target:
        return ()
    states: list[datetime] = []
    state = first_bucket_end_strictly_after(earliest)
    while state < target:
        states.append(state)
        state += timedelta(minutes=5)
    final_state = target - timedelta(seconds=1)
    if final_state > earliest and (not states or states[-1] != final_state):
        states.append(final_state)
    return tuple(states)


def select_latest_eligible(
    vintages: tuple[VintageAvailability, ...],
    *,
    product: Product,
    target_datetime: datetime,
    as_of_datetime: datetime,
) -> VintageAvailability | None:
    """Select by the strict historical information rule.

    Conflicting rows with the same natural key and availability timestamp are
    rejected instead of depending on database or input order.
    """
    target = ensure_nem_datetime(target_datetime, name="target")
    as_of = ensure_nem_datetime(as_of_datetime, name="as-of")
    if not as_of < target:
        raise ValueError("as-of must be strictly before target")
    eligible = tuple(
        item
        for item in vintages
        if item.product is product
        and ensure_nem_datetime(item.target_datetime) == target
        and ensure_nem_datetime(item.available_at) < as_of
        and ensure_nem_datetime(item.available_at) < target
    )
    conflicts: dict[tuple[str, datetime], set[str]] = {}
    for item in eligible:
        key = (item.natural_key, ensure_nem_datetime(item.available_at))
        conflicts.setdefault(key, set()).add(item.content_fingerprint)
    bad_keys = tuple(key for key, fingerprints in conflicts.items() if len(fingerprints) > 1)
    if bad_keys:
        detail = ", ".join(f"{key[0]} at {key[1].isoformat()}" for key in bad_keys)
        raise AmbiguousSourceError(f"Conflicting equally available source records: {detail}")
    if not eligible:
        return None
    latest_time = max(ensure_nem_datetime(item.available_at) for item in eligible)
    latest = tuple(
        item for item in eligible if ensure_nem_datetime(item.available_at) == latest_time
    )
    distinct = {(item.natural_key, item.content_fingerprint) for item in latest}
    if len(distinct) > 1:
        raise AmbiguousSourceError(
            f"Multiple distinct {product} vintages share latest availability "
            f"{latest_time.isoformat()}"
        )
    return min(latest, key=lambda item: item.vintage_id)


def build_asof_references(
    target_datetime: datetime,
    p5_vintages: tuple[VintageAvailability, ...],
    p30_vintages: tuple[VintageAvailability, ...],
) -> tuple[AsofReference, ...]:
    """Create ID references only; native points are never copied per state."""
    target = ensure_nem_datetime(target_datetime, name="target")
    compatible = is_native_p30_target(target)
    relevant = tuple(p5_vintages) + (tuple(p30_vintages) if compatible else ())
    eligible_availability = tuple(
        ensure_nem_datetime(item.available_at)
        for item in relevant
        if ensure_nem_datetime(item.target_datetime) == target
        and ensure_nem_datetime(item.available_at) < target
    )
    if not eligible_availability:
        return ()
    references: list[AsofReference] = []
    for as_of in decision_states(min(eligible_availability), target):
        p5 = select_latest_eligible(
            p5_vintages,
            product=Product.P5,
            target_datetime=target,
            as_of_datetime=as_of,
        )
        p30 = (
            select_latest_eligible(
                p30_vintages,
                product=Product.P30,
                target_datetime=target,
                as_of_datetime=as_of,
            )
            if compatible
            else None
        )
        if p5 is not None:
            status = CurveAvailabilityStatus.AVAILABLE
        elif p30 is not None:
            status = CurveAvailabilityStatus.P5_NOT_YET_AVAILABLE
        else:
            status = CurveAvailabilityStatus.NO_ELIGIBLE_SOURCE
        references.append(
            AsofReference(
                target_datetime=target,
                as_of_datetime=as_of,
                p5_vintage_id=p5.vintage_id if p5 else None,
                p30_vintage_id=p30.vintage_id if p30 else None,
                native_p30_compatible=compatible,
                availability_status=status,
            )
        )
    return tuple(references)
