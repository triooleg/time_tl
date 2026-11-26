"""Проверки локального PNG и математической модели суточной шкалы."""

from collections import Counter
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from time_tl.bot.power_card import render_power_png
from time_tl.bot.power_card_model import UNKNOWN, card_intervals, prepare_card, timeline
from time_tl.bot.power_card_text import duration_label
from time_tl.bot.power_service import PowerUx, _time_range
from time_tl.domain.power_outages.models import (
    PowerDaySchedule,
    PowerInterval,
    PowerProvider,
    PowerPublicationStatus,
    PowerScheduleView,
    PowerState,
    ScheduleKind,
    SourceStatus,
)
from time_tl.domain.power_outages.normalization import day_bounds

DAY = date(2026, 11, 26)
CREATED = datetime(2026, 11, 26, 19, 9, tzinfo=UTC)
UPDATED = datetime(2026, 11, 26, 5, 27, tzinfo=UTC)


def view(off, *, group="6.1", day=DAY, blank=PowerState.POWER_EXPECTED,
         publication=PowerPublicationStatus.PLANNED):
    start, end = day_bounds(day)
    parts, cursor = [], start
    if publication is not PowerPublicationStatus.NO_SCHEDULE:
        for left, right in off:
            a, b = start + timedelta(hours=left), start + timedelta(hours=right)
            if cursor < a:
                parts.append(PowerInterval(group, cursor, a, blank))
            state = (
                PowerState.POSSIBLE_OUTAGE if publication is PowerPublicationStatus.REFERENCE_ONLY
                else PowerState.OUTAGE_CONFIRMED
            )
            parts.append(PowerInterval(group, a, b, state))
            cursor = b
        if cursor < end:
            parts.append(PowerInterval(group, cursor, end, blank))
    schedule = PowerDaySchedule(
        PowerProvider.DTEK, group, day, ScheduleKind.CONFIRMED_DAY, tuple(parts),
        publication_status=publication,
    )
    return PowerScheduleView(
        PowerProvider.DTEK, group, SourceStatus.FRESH, CREATED, CREATED, schedule,
        region_name="Дніпропетровська область", source_updated_at=UPDATED,
    )


@pytest.mark.parametrize("ranges", [
    ((7, 8),), ((7, 8), (13, 20)), ((7, 8), (13, 20), (22, 24)),
    ((0, .5), (7, 8), (13, 20), (22, 24)), ((0, 24),), (),
])
def test_schedule_cards_have_exact_counts_and_dynamic_height(ranges):
    card = prepare_card(view(ranges), DAY, SourceStatus.FRESH, CREATED, "uk-UA")
    assert card.total_seconds == int(sum(end - start for start, end in ranges) * 3600)
    assert len(card.slots) == 48 and len(card.intervals) == len(ranges)
    counts = Counter(slot[0][0] for slot in card.slots)
    assert counts["outage"] == card.total_seconds // 1800
    assert counts["power"] == 48 - counts["outage"]
    if len(ranges) == 3:
        assert counts == {"outage": 20, "power": 28}
        assert duration_label(card.total_seconds, "uk") == "10 год"
        assert _time_range(card.intervals[-1], DAY) == "22:00–24:00"
    png = render_power_png(card)
    with Image.open(BytesIO(png)) as image:
        assert image.mode == "RGB" and image.width == 1080
        assert image.height > image.width
        if len(ranges) > 3:
            assert image.height > 1100
        image.verify()


def test_partial_interval_and_overlap_use_proportional_coverage():
    start, end = day_bounds(DAY)
    first = PowerInterval("6.1", start - timedelta(minutes=10), start + timedelta(minutes=10),
                          PowerState.OUTAGE_CONFIRMED)
    second = PowerInterval("6.1", start, start + timedelta(minutes=15), PowerState.OUTAGE_CONFIRMED)
    final = PowerInterval("6.1", end - timedelta(minutes=17), end + timedelta(hours=1),
                          PowerState.OUTAGE_CONFIRMED)
    normalized = card_intervals("6.1", DAY, (final, second, first))
    assert normalized[0].starts_at == start and normalized[-1].ends_at == end
    assert len(normalized) == 3
    slots = timeline(DAY, normalized)
    assert slots[0] == (("outage", .5), ("unknown", .5))
    assert slots[-1] == (("unknown", 13 / 30), ("outage", 17 / 30))


@pytest.mark.parametrize(("day", "hours"), [(date(2026, 3, 29), 23), (date(2026, 10, 25), 25)])
def test_dst_preserves_elapsed_duration_and_wall_clock_scale(day, hours):
    card = prepare_card(view(((0, hours),), day=day), day, SourceStatus.FRESH, CREATED, "en")
    assert card.dst and card.total_seconds == hours * 3600 and len(card.slots) == 48
    assert sum(slot == UNKNOWN for slot in card.slots) == (2 if hours == 23 else 0)
    assert _time_range(card.intervals[0], day).split("–")[1].startswith("24:00")


def test_incomplete_expired_or_unpublished_never_yields_green():
    uncertain = view(((7, 8),), blank=PowerState.UNKNOWN,
                     publication=PowerPublicationStatus.REFERENCE_ONLY)
    card = prepare_card(uncertain, DAY, SourceStatus.FRESH, CREATED, None)
    assert card.status == "reference"
    assert Counter(slot[0][0] for slot in card.slots) == {"outage": 2, "unknown": 46}
    waiting = view((), publication=PowerPublicationStatus.NO_SCHEDULE)
    absent = prepare_card(waiting, DAY, SourceStatus.FRESH, CREATED, None)
    stale = prepare_card(uncertain, DAY, SourceStatus.STALE, CREATED, None)
    assert [absent.status, stale.status] == ["waiting", "stale"]
    for value in (absent, stale):
        assert value.total_seconds is None and value.slots == (UNKNOWN,) * 48


@pytest.mark.parametrize("stamp", ["last_success_at", "source_checked_at"])
async def test_png_rechecks_ttl_at_creation_after_an_async_cache_read(monkeypatch, stamp):
    state = replace(view(()), **{stamp: CREATED - timedelta(seconds=1800)})
    port = SimpleNamespace(day=AsyncMock(return_value=state))
    readings = iter((CREATED, CREATED + timedelta(seconds=1)))
    ux = PowerUx(port, clock=lambda: next(readings))
    cards = []

    def render(card):
        cards.append(card)
        return b"PNG"

    monkeypatch.setattr("time_tl.bot.power_card.render_power_png", render)
    assert await ux.card(1, DAY, PowerProvider.DTEK, "6.1") == (b"PNG", None)
    card, = cards
    assert card.status == "stale" and card.total_seconds is None
    assert card.slots == (UNKNOWN,) * 48


def test_localization_wrapping_and_changed_schedule_are_encoded_without_image_cache():
    first = view(((7, 8),), group="1.2")
    long_region = "Дуже довга назва області для перевірки перенесення тексту " * 5
    first = replace(first, region_name=long_region)
    ukrainian = prepare_card(first, DAY, SourceStatus.FRESH, CREATED, "ru")
    english = prepare_card(first, DAY, SourceStatus.FRESH, CREATED, "en-US")
    changed = prepare_card(view(((13, 20),), group="1.2"), DAY, SourceStatus.FRESH, CREATED, "en")
    assert ukrainian.language == "uk" and english.language == "en"
    assert (english.updated, english.created) == (UPDATED, CREATED)
    assert duration_label(27000, "uk") == "7 год 30 хв"
    original = render_power_png(english)
    revised = render_power_png(changed)
    assert original != render_power_png(ukrainian) and original != revised
    with Image.open(BytesIO(original)) as long, Image.open(BytesIO(revised)) as short:
        assert long.height > short.height
