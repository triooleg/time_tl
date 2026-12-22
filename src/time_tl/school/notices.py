"""Optional school notices. Only opaque task revisions enter the shared outbox."""

import asyncio
import logging
import os
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from time_tl.infrastructure.db.models import OutboxMessage, User

from .provider import KYIV, homework_text
from .store import DEFAULT_REMINDER, Store, digest, revision, secret

KIND = "SCHOOL_HOMEWORK"


def active() -> bool:
    return os.getenv("SCHOOL_NOTICES") == "1" and bool(os.getenv("SCHOOL_DB"))


def read(uid: int | None = None, *, calendar_only: bool = False) -> Any:
    path = os.environ["SCHOOL_DB"]
    with closing(
        sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=0.1)
    ) as db:
        if uid is None:
            return [
                r[0]
                for r in db.execute(
                    "SELECT uid FROM account WHERE error IS NULL AND snapshot IS NOT NULL"
                )
            ]
        row = db.execute(
            "SELECT snapshot,updated FROM account WHERE uid=? "
            "AND (error IS NULL OR (? AND error='unavailable')) AND candidate IS NULL",
            (uid, calendar_only),
        ).fetchone()
        if not row or not row[0]:
            return None
        data = Store(path, secret("SCHOOL_CACHE_KEY")).decode(uid, row[0])
        if calendar_only:
            return {
                "holiday_ranges": data.get("holiday_ranges", []),
                "breaks": data.get("breaks", []),
            }
        return (
            dict(data, updated=row[1])
            if data.get("notify") is True or data.get("journal_enabled") is True
            else None
        )


def day_off(data: Any, day: date) -> bool:
    if not isinstance(data, dict):
        return False
    stamp = day.isoformat()
    if stamp in data.get("breaks", []):
        return True
    return any(start <= stamp <= end for start, end in data.get("holiday_ranges", []))


async def lesson_paused(uid: int, now: datetime) -> bool:
    if not os.getenv("SCHOOL_DB"):
        return False
    try:
        calendar = await asyncio.to_thread(read, uid, calendar_only=True)
        return day_off(calendar, now.astimezone(KYIV).date())
    except Exception:
        logging.getLogger(__name__).warning("School calendar unavailable")
        return False


def notice(
    data: Any, now: datetime, previous: list[str] | None
) -> tuple[dict[str, Any], str] | None:
    today = now.astimezone(KYIV).date()
    tomorrow = today + timedelta(days=1)
    if day_off(data, today) or day_off(data, tomorrow):
        return None
    if not data or data.get("for") != tomorrow.isoformat() or not data.get("today_lessons"):
        return None
    if not 0 <= now.timestamp() - data["updated"] <= 2100:
        return None
    end = max(
        datetime.strptime(span.replace("–", "-").split("-")[1].strip(), "%H:%M").time()
        for span, _ in data["today_lessons"]
    )
    if now < datetime.combine(today, end, KYIV):
        return None
    rows = [x for x in data["items"] if x["day"] == tomorrow.isoformat()]
    if previous is not None:
        # Ignore legacy post11 keys for records without a deadline. A display
        # correction alone should not send a new change notification.
        excluded = {revision(x) for x in rows if x["undated"]}
        previous = [key for key in previous if key not in excluded]
    items = sorted(
        (x for x in rows if not x["undated"]),
        key=lambda x: x["id"],
    )
    keys = [revision(x) for x in items]
    if keys == previous:
        return None
    prior = set(previous or [])
    title = "📚 ДЗ на завтра" if previous is None else "📝 Зміни в ДЗ на завтра"
    lines = [f"{title} · {tomorrow:%d.%m.%Y}"]
    if not items and previous is None:
        lines.append("У щоденнику завдань на завтра не знайдено.")
    if prior.difference(keys):
        lines.append("Деякі завдання змінено або знято. Перевірте список.")
    append_tasks(lines, [x for x in items if revision(x) not in prior], data["done"])
    payload = {
        "day": today.isoformat(),
        "keys": keys,
        "previous": previous,
        "valid_until": datetime.combine(tomorrow, time.min, KYIV).isoformat(),
    }
    return payload, "\n".join(lines)


def append_tasks(lines: list[str], items: list[Any], done: list[str]) -> None:
    # Reserve space for each subject, even when the first description is long.
    budget = max(0, 1700 // max(1, len(items)) - 80)
    for item in items:
        flag = "✅ Виконано" if item["submitted"] or revision(item) in done else "⬜ Не виконано"
        text = homework_text(item["text"])
        detail = text if len(text) <= budget else text[:budget] + "…"
        line = f"{flag} · {item['subject'][:48]}" + (" (без строку)" if item["undated"] else "")
        if budget:
            line += f" — {detail}"
        if sum(map(len, lines)) + len(line) > 1850:
            lines.append("…")
            break
        lines.append(line)
    lines.append("\nПовний список → Домашні завдання → На завтра")


def reminder(
    data: Any, now: datetime, previous: list[str] | None
) -> tuple[dict[str, Any], str] | None:
    if previous is not None or not data or not 0 <= now.timestamp() - data["updated"] <= 2100:
        return None
    today = now.astimezone(KYIV).date()
    tomorrow = today + timedelta(days=1)
    if day_off(data, today) or day_off(data, tomorrow):
        return None
    clock = data.get("reminder_time", DEFAULT_REMINDER)
    start = datetime.combine(today, time.fromisoformat(clock), KYIV)
    until = min(start + timedelta(minutes=30), datetime.combine(tomorrow, time.min, KYIV))
    if data.get("for") != tomorrow.isoformat() or not start <= now < until:
        return None
    items = sorted(
        (
            x
            for x in data["items"]
            if x["day"] == tomorrow.isoformat()
            and not x["undated"]
            and not x["submitted"]
            and revision(x) not in data["done"]
        ),
        key=lambda x: x["id"],
    )
    if not items:
        return None
    lines = [f"⏰ Залишилось виконати на завтра · {tomorrow:%d.%m.%Y}"]
    append_tasks(lines, items, data["done"])
    return {
        "day": today.isoformat(),
        "slot": "reminder",
        "keys": [revision(x) for x in items],
        "previous": None,
        "valid_until": until.isoformat(),
        "clock": clock,
    }, "\n".join(lines)


def event_key(owner: str, payload: dict[str, Any]) -> str:
    import json

    return "school:" + digest(owner + json.dumps(payload, sort_keys=True))


async def plan(factory: Any, uid: int, now: datetime) -> None:
    data = await asyncio.to_thread(read, uid)
    if not data:
        return
    if data.get("notify"):
        await _plan_slot(factory, uid, now, data, None)
        if reminder(data, now, None):
            await _plan_slot(factory, uid, now, data, "reminder")
    if data.get("journal_enabled"):
        for kind, state in data.get("journal", {}).items():
            if state.get("ready"):
                for key in state["pending"]:
                    await _plan_slot(factory, uid, now, data, f"{kind}:{key}")


def render_slot(
    data: Any, now: datetime, slot: str | None, previous: list[str] | None
) -> tuple[dict[str, Any], str] | None:
    if not data or not 0 <= now.timestamp() - data["updated"] <= 2100:
        return None
    if slot is None or slot == "reminder":
        if not data.get("notify"):
            return None
        return (reminder if slot else notice)(data, now, previous)
    if not data.get("journal_enabled") or previous is not None:
        return None
    kind, _, key = slot.partition(":")
    state = data.get("journal", {}).get(kind, {})
    event = state.get("pending", {}).get(key)
    if not state.get("ready") or not event or event["until"] <= now.timestamp():
        return None
    expiry = datetime.fromtimestamp(event["until"], UTC)
    return {
        "day": (expiry - timedelta(days=1)).astimezone(KYIV).date().isoformat(),
        "slot": slot,
        "keys": [key],
        "previous": None,
        "valid_until": expiry.isoformat(),
    }, event["body"]


async def _plan_slot(factory: Any, uid: int, now: datetime, data: Any, slot: str | None) -> None:
    async with factory() as session, session.begin():
        owner = await session.scalar(select(User.id).where(User.telegram_user_id == uid))
        if not owner:
            return
        day = now.astimezone(KYIV).date().isoformat()
        if slot and slot != "reminder":
            candidate = render_slot(data, now, slot, None)
            if not candidate:
                return
            day = candidate[0]["day"]
        last = await session.scalar(
            select(OutboxMessage)
            .where(
                OutboxMessage.aggregate_type == "school",
                OutboxMessage.aggregate_id == str(owner),
                OutboxMessage.event_type == KIND,
                OutboxMessage.payload["day"].astext == day,
                (
                    OutboxMessage.payload["slot"].astext == slot
                    if slot
                    else OutboxMessage.payload["slot"].astext.is_(None)
                ),
            )
            .order_by(OutboxMessage.created_at.desc())
            .limit(1)
        )
        previous = None
        if last:
            if last.delivered_at:
                previous = last.payload["keys"]
            elif (
                last.dead_at
                and not last.dispatch_started_at
                and not last.indeterminate_at
                and not last.claimed_at
                and not last.attempts
                and last.last_error_code
                in {
                    "delivery_policy_changed",
                    "final_delivery_policy_changed",
                    "invalid_school_payload",
                }
            ):
                # Terminal rows are immutable. Only a known pre-send cancellation
                # permits a new id, chained to that cancellation for uniqueness.
                previous = last.payload["previous"]
            else:
                return
        result = render_slot(data, now, slot, previous)
        if result:
            payload, _ = result
            payload["after"] = str(last.id) if last else ""
            await session.execute(
                insert(OutboxMessage)
                .values(
                    aggregate_type="school",
                    aggregate_id=str(owner),
                    event_type=KIND,
                    event_key=event_key(str(owner), payload),
                    payload=payload,
                    available_at=now,
                )
                .on_conflict_do_nothing(index_elements=["event_key"])
            )


async def current(
    uid: int, payload: dict[str, Any], now: datetime, *, holiday_skip: list[str] | None = None
) -> str | None:
    try:
        data = await asyncio.to_thread(read, uid)
        today = now.astimezone(KYIV).date()
        paused = payload.get("slot") in (None, "reminder") and (
            day_off(data, today) or day_off(data, today + timedelta(days=1))
        )
        if paused:
            # Validate the original event before classifying an intentional skip.
            data = dict(data, breaks=[], holiday_ranges=[])
        result = render_slot(data, now, payload.get("slot"), payload["previous"])
        if result and dict(result[0], after=payload["after"]) == {
            k: v for k, v in payload.items() if k != "telegram_chat_id"
        }:
            if paused:
                if holiday_skip is not None:
                    holiday_skip.append("school_holiday")
                return None
            return result[1]
    except Exception:
        logging.getLogger(__name__).warning("School snapshot unavailable")
    return None


async def loop(factory: Any) -> None:
    logger = logging.getLogger(__name__)
    while True:
        try:
            for uid in await asyncio.to_thread(read):
                try:
                    await plan(factory, uid, datetime.now(UTC))
                except Exception:
                    logger.warning("School planning skipped for one account")
        except Exception:
            logger.warning("School planner unavailable")
        await asyncio.sleep(10)
