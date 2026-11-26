"""Готовит данные изображения из проверенного представления локального кеша."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta

from time_tl.domain.power_outages.models import (
    PowerInterval,
    PowerPublicationStatus,
    PowerScheduleView,
    PowerState,
    SourceStatus,
    aware,
)
from time_tl.domain.power_outages.normalization import KYIV, day_bounds, normalize_intervals

from .power_card_text import card_language

Slot = tuple[tuple[str, float], ...]
UNKNOWN: Slot = (("unknown", 1.0),)
HALF_HOUR = timedelta(minutes=30)
OUTAGES = {PowerState.OUTAGE_CONFIRMED, PowerState.POSSIBLE_OUTAGE}


@dataclass(frozen=True)
class CardData:
    region: str | None
    provider: str
    group: str
    day: date
    updated: datetime | None
    created: datetime
    intervals: tuple[PowerInterval, ...]
    slots: tuple[Slot, ...]
    total_seconds: int | None
    status: str
    dst: bool
    language: str


def _color(state: PowerState) -> str:
    if state in OUTAGES:
        return "outage"
    if state is PowerState.POWER_EXPECTED:
        return "power"
    return "unknown"


def card_intervals(
    group: str, day: date, intervals: tuple[PowerInterval, ...],
) -> tuple[PowerInterval, ...]:
    """Ограничивает интервалы выбранными сутками и объединяет одинаковые состояния."""
    lower, upper = day_bounds(day)
    merged: list[PowerInterval] = []
    for item in sorted(intervals, key=lambda part: aware(part.starts_at)):
        start, end = max(lower, aware(item.starts_at)), min(upper, aware(item.ends_at))
        if start >= end:
            continue
        if item.group_id != group:
            raise ValueError("power card group mismatch")
        if merged and start <= merged[-1].ends_at and item.state is merged[-1].state:
            merged[-1] = replace(merged[-1], ends_at=max(merged[-1].ends_at, end))
        else:
            merged.append(replace(item, starts_at=start, ends_at=end))
    return normalize_intervals(group, tuple(merged), day)


def timeline(day: date, intervals: tuple[PowerInterval, ...]) -> tuple[Slot, ...]:
    """48 делений по местным часам. Повторный час с разными данными остаётся серым."""
    start, end = day_bounds(day)
    observations: list[list[Slot]] = [[] for _ in range(48)]
    for step in range(int((end - start) / HALF_HOUR)):
        lower = start + HALF_HOUR * step
        upper = lower + HALF_HOUR
        wall = lower.astimezone(KYIV)
        cursor = lower
        pieces: list[tuple[str, float]] = []
        for interval in intervals:
            left, right = max(lower, aware(interval.starts_at)), min(upper, aware(interval.ends_at))
            if left < right:
                if left > cursor:
                    pieces.append(("unknown", (left - cursor) / HALF_HOUR))
                pieces.append((_color(interval.state), (right - left) / HALF_HOUR))
                cursor = right
        if cursor < upper:
            pieces.append(("unknown", (upper - cursor) / HALF_HOUR))
        observations[wall.hour * 2 + wall.minute // 30].append(tuple(pieces))
    return tuple(
        variants[0] if variants and all(item == variants[0] for item in variants) else UNKNOWN
        for variants in observations
    )


def prepare_card(
    view: PowerScheduleView, day: date, status: SourceStatus, created: datetime,
    language: str | None,
) -> CardData:
    schedule = view.schedule
    intervals: tuple[PowerInterval, ...] = ()
    total: int | None = None
    if status is SourceStatus.STALE:
        label = "stale"
    elif status is not SourceStatus.FRESH or schedule is None:
        label = "unavailable"
    elif schedule.publication_status is PowerPublicationStatus.NO_SCHEDULE:
        label = "waiting"
    elif schedule.publication_status is PowerPublicationStatus.EMERGENCY:
        label = "emergency"
    elif schedule.publication_status in {
        PowerPublicationStatus.PLANNED, PowerPublicationStatus.REFERENCE_ONLY,
    } and schedule.intervals:
        intervals = card_intervals(view.group_id, day, schedule.intervals)
        total = sum(int((aware(item.ends_at) - aware(item.starts_at)).total_seconds())
                    for item in intervals if item.state in OUTAGES)
        reference = schedule.publication_status is PowerPublicationStatus.REFERENCE_ONLY
        label = "reference" if reference else "intervals"
        if not total:
            if all(item.state is PowerState.POWER_EXPECTED for item in intervals):
                label = "none"
            else:
                label, total = "unavailable", None
    else:
        label = "unavailable"
    start, end = day_bounds(day)
    return CardData(
        view.region_name, view.provider.label, view.group_id, day, view.source_updated_at,
        aware(created), tuple(item for item in intervals if item.state in OUTAGES),
        timeline(day, intervals), total, label, end - start != timedelta(days=1),
        card_language(language),
    )
