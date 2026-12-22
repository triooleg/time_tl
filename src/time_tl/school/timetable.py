"""Import only published dates into an otherwise vacant Time TL schedule."""

import asyncio
import logging
import os
from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any

from time_tl.domain.schedule import DateOverride, Lesson, ScheduleProfile

from .provider import KYIV
from .store import Store, digest, secret


def profile(data: dict[str, Any], today: date, public_id: str) -> ScheduleProfile:
    tomorrow = today + timedelta(days=1)
    if data["for"] != tomorrow.isoformat():
        raise ValueError("wrong timetable date")
    dates = dict(data.get("timetable", {}))
    dates[today.isoformat()] = data["today_lessons"]
    dates[tomorrow.isoformat()] = data["lessons"]
    entries = []
    for key, rows in sorted(dates.items()):
        day = date.fromisoformat(key)
        if not today <= day <= today + timedelta(days=6):
            raise ValueError("outside timetable window")
        lessons = []
        for span, title in rows:
            start, end = span.replace("–", "-").split("-")
            lessons.append(
                Lesson(
                    datetime.strptime(start.strip(), "%H:%M").time(),
                    datetime.strptime(end.strip(), "%H:%M").time(),
                    title,
                )
            )
        entries.append(DateOverride(day, tuple(lessons), day_off=not lessons))
    return ScheduleProfile(public_id, "Моя школа", overrides=tuple(entries), active=True)


def merge_dates(current: ScheduleProfile, incoming: ScheduleProfile) -> ScheduleProfile:
    """Keep persisted lesson IDs and do not infer deletion from missing dates."""
    old = {o.day: o for o in current.overrides}
    start = min(o.day for o in incoming.overrides)
    merged = {d: o for d, o in old.items() if start <= d < start + timedelta(days=7)}
    for override in incoming.overrides:
        saved = old.get(override.day)
        previous = {lesson: lesson for lesson in saved.lessons} if saved else {}
        merged[override.day] = replace(
            override, lessons=tuple(previous.get(lesson, lesson) for lesson in override.lessons)
        )
    return replace(incoming, overrides=tuple(merged[d] for d in sorted(merged)))


def fingerprint(profile: ScheduleProfile) -> str:
    # The generated schedule is date-only. Never adopt a profile with join links.
    if profile.rules or any(x.join_url for o in profile.overrides for x in o.lessons):
        raise ValueError("manual schedule")
    return digest(repr(profile))


async def sync(store: Store, repository: Any, key: tuple[int, str, int], today: date) -> None:
    uid, generation, _ = key
    data = await asyncio.to_thread(store.timetable_state, *key)
    if not data:
        return
    state = data.get("import_state") or {}
    if state.get("status") == "preserved":
        return
    if data.get("for") != (today + timedelta(days=1)).isoformat():
        return

    async def current() -> bool:
        return await asyncio.to_thread(store.timetable_state, *key) is not None

    try:
        incoming = profile(data, today, state.get("id", generation))
    except (TypeError, ValueError, KeyError):
        await asyncio.to_thread(store.timetable_state, *key, dict(state, status="invalid"))
        return

    async def prepare(target: ScheduleProfile, version: int) -> None:
        pending = dict(
            state,
            status="pending",
            id=target.profile_id,
            expected=version,
            fingerprint=fingerprint(target),
        )
        if not await asyncio.to_thread(store.timetable_state, *key, pending):
            raise LookupError

    result = await repository.sync_school_timetable(
        uid, incoming, state.get("version"), current, pending=state, prepare=prepare
    )
    if result != state:
        await asyncio.to_thread(store.timetable_state, *key, result)


async def follow(repository: Any) -> None:
    logger = logging.getLogger(__name__)
    seen: set[tuple[int, str, int]] = set()
    while True:
        try:
            store = Store(os.environ["SCHOOL_DB"], secret("SCHOOL_CACHE_KEY"))
            candidates = set(await asyncio.to_thread(store.timetable_candidates))
            seen.intersection_update(candidates)
            for key in candidates - seen:
                try:
                    await sync(store, repository, key, datetime.now(KYIV).date())
                    seen.add(key)
                except Exception as exc:
                    logger.warning("School timetable import deferred: %s", type(exc).__name__)
        except Exception as exc:
            logger.warning("School timetable cache unavailable: %s", type(exc).__name__)
        await asyncio.sleep(10)
