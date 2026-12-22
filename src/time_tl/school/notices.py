"""Optional school notices. Only opaque task revisions enter the shared outbox."""

import asyncio
import logging
import os
import sqlite3
from contextlib import closing
from datetime import UTC, datetime, time, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import and_, select
from sqlalchemy.dialects.postgresql import insert

from time_tl.infrastructure.db.models import OutboxMessage, User

from .provider import KYIV
from .store import Store, digest, revision, secret

KIND = "SCHOOL_HOMEWORK"


def active() -> bool:
    return os.getenv("SCHOOL_NOTICES") == "1" and bool(os.getenv("SCHOOL_DB"))


def read(uid: int | None = None) -> Any:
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
            "AND error IS NULL AND candidate IS NULL",
            (uid,),
        ).fetchone()
        if not row or not row[0]:
            return None
        data = Store(path, secret("SCHOOL_CACHE_KEY")).decode(uid, row[0])
        return dict(data, updated=row[1]) if data.get("notify") is True else None


def notice(
    data: Any, now: datetime, previous: list[str] | None
) -> tuple[dict[str, Any], str] | None:
    today = now.astimezone(KYIV).date()
    tomorrow = today + timedelta(days=1)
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
    items = sorted(
        (
            x
            for x in data["items"]
            if x["day"] in (today.isoformat(), tomorrow.isoformat())
            or data["assigned"].get(str(x["id"])) == today.isoformat()
        ),
        key=lambda x: (x["day"], x["id"]),
    )
    keys = [revision(x) for x in items]
    if keys == previous:
        return None
    prior = set(previous or [])
    lines = [
        ("📚 ДЗ після уроків" if previous is None else "📝 Зміни в ДЗ") + f" · {today:%d.%m.%Y}"
    ]
    if not items and previous is None:
        lines.append("У щоденнику завдань на сьогодні й завтра не знайдено.")
    if prior.difference(keys):
        lines.append("Деякі завдання змінено або знято. Перевірте список.")
    last = ""
    for key, item in zip(keys, items, strict=True):
        if key in prior:
            continue
        if item["day"] != last:
            last = item["day"]
            label = (
                "Сьогодні"
                if last == today.isoformat()
                else "Завтра"
                if last == tomorrow.isoformat()
                else "Інша дата"
            )
            lines.append(f"\n{label} · {datetime.fromisoformat(last):%d.%m.%Y}")
        flag = "✅" if item["submitted"] or key in data["done"] else "•"
        line = (
            f"{flag} {item['subject'][:90]}"
            + (" (без строку)" if item["undated"] else "")
            + f" — {item['text']}"
        )
        if sum(map(len, lines)) + len(line) > 1600:
            lines.append(line[:180] + "…")
            break
        lines.append(line)
    lines.append("\nПовний список → Домашні завдання → Завдання на дату")
    payload = {
        "day": today.isoformat(),
        "keys": keys,
        "previous": previous,
        "valid_until": datetime.combine(tomorrow, time.min, KYIV).isoformat(),
    }
    return payload, "\n".join(lines)


def event_key(owner: str, payload: dict[str, Any]) -> str:
    import json

    return "school:" + digest(owner + json.dumps(payload, sort_keys=True))


async def plan(factory: Any, uid: int, now: datetime) -> None:
    data = await asyncio.to_thread(read, uid)
    if not data or not data.get("notify"):
        return
    async with factory() as session, session.begin():
        owner = await session.scalar(select(User.id).where(User.telegram_user_id == uid))
        if not owner:
            return
        day = now.astimezone(KYIV).date().isoformat()
        last = await session.scalar(
            select(OutboxMessage)
            .where(
                OutboxMessage.aggregate_type == "school",
                OutboxMessage.aggregate_id == str(owner),
                OutboxMessage.event_type == KIND,
                OutboxMessage.payload["day"].astext == day,
                (OutboxMessage.dead_at.is_(None) | OutboxMessage.indeterminate_at.is_not(None)),
            )
            .order_by(OutboxMessage.created_at.desc())
            .limit(1)
        )
        if last and not last.delivered_at:
            return
        result = notice(data, now, last.payload["keys"] if last else None)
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
                .on_conflict_do_update(
                    index_elements=["event_key"],
                    set_={"dead_at": None, "last_error_code": None, "available_at": now},
                    where=and_(
                        OutboxMessage.dead_at.is_not(None),
                        OutboxMessage.delivered_at.is_(None),
                        OutboxMessage.claimed_at.is_(None),
                        OutboxMessage.dispatch_started_at.is_(None),
                        OutboxMessage.indeterminate_at.is_(None),
                        OutboxMessage.last_error_code.in_(
                            (
                                "delivery_policy_changed",
                                "final_delivery_policy_changed",
                                "invalid_school_payload",
                            )
                        ),
                    ),
                )
            )


async def current(uid: int, payload: dict[str, Any], now: datetime) -> str | None:
    try:
        result = notice(await asyncio.to_thread(read, uid), now, payload["previous"])
        if result and dict(result[0], after=payload["after"]) == {
            k: v for k, v in payload.items() if k != "telegram_chat_id"
        }:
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
