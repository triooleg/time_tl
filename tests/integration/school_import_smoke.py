import asyncio
import os
from datetime import UTC, date, datetime
from unittest.mock import AsyncMock
from uuid import uuid4

from sqlalchemy import select

from time_tl.application.schedule_worker import PlannedOutboxMessage
from time_tl.infrastructure.db.accounts import AsyncPostgresAccountRepository
from time_tl.infrastructure.db.engine import create_engine, create_session_factory
from time_tl.infrastructure.db.models import (
    Base,
    DateOverride,
    OutboxMessage,
    OverrideLesson,
    RuleLesson,
    ScheduleProfile,
    ScheduleRule,
    User,
)
from time_tl.infrastructure.db.workers import PostgresScheduleWorkerRepository
from time_tl.school.timetable import fingerprint, profile


async def main():
    engine = create_engine("postgresql+asyncpg://postgres@127.0.0.1/postgres")
    f = create_session_factory(engine)
    async with engine.begin() as c:
        await c.run_sync(
            Base.metadata.create_all,
            tables=[
                x.__table__
                for x in (
                    User,
                    OutboxMessage,
                    ScheduleProfile,
                    DateOverride,
                    ScheduleRule,
                    RuleLesson,
                    OverrideLesson,
                )
            ],
        )
    uid = uuid4().int % (10**12)
    async with f() as db, db.begin():
        db.add(User(telegram_user_id=uid))
    repo = AsyncPostgresAccountRepository(f)
    today = date(2026, 12, 22)
    data = {"today_lessons": [["8:00-8:40", "Мова"]], "lessons": [], "for": "2026-12-23"}
    key = uuid4().hex
    first = profile(data, today, key)
    yes = AsyncMock(return_value=True)
    try:
        await repo.sync_school_timetable(uid, first, None, AsyncMock(return_value=False))
    except LookupError:
        pass
    else:
        raise AssertionError("stale import")
    result = await asyncio.gather(
        *(repo.sync_school_timetable(uid, first, None, yes) for _ in range(2))
    )
    assert sorted(x["status"] for x in result) == ["imported", "preserved"]
    assert (await repo.sync_school_timetable(uid, first, 1, yes))["version"] == 1
    data["lessons"] = [["09:00-09:40", "Історія"]]
    new = profile(data, today, key)
    pending = {"status": "pending", "expected": 1, "fingerprint": fingerprint(first)}
    restored = await repo.sync_school_timetable(uid, first, None, yes, pending=pending)
    assert restored["version"] == 1
    async with f() as db, db.begin():
        row = await db.scalar(select(ScheduleProfile).where(ScheduleProfile.public_id == key))
        before = (await repo._load_profile(db, row)).overrides[0].lessons[0].storage_ref
        assert before
        msg = OutboxMessage(
            event_key=uuid4().hex,
            aggregate_type="schedule",
            aggregate_id=str(row.user_id),
            event_type="LESSON_REMINDER",
            payload={"profile_revision": 1},
        )
        db.add(msg)
    try:
        await repo.sync_school_timetable(uid, new, 1, yes)
    except BlockingIOError:
        pass
    else:
        raise AssertionError("pending reminder invalidated")
    async with f() as db, db.begin():
        waiting = await db.get(OutboxMessage, msg.id)
        waiting.delivered_at = datetime.now(UTC)
    assert (await repo.sync_school_timetable(uid, new, 1, yes))["version"] == 2
    planner = PostgresScheduleWorkerRepository(f, stale_after_seconds=180)
    event = uuid4().hex

    def plan(version, profile_id):
        return PlannedOutboxMessage(
            event,
            msg.aggregate_id,
            "LESSON_REMINDER",
            {"profile_revision": version},
            datetime.now(UTC),
            profile_id,
        )

    assert await planner.enqueue_deduplicated((plan(1, key), plan(2, "other"))) == 0
    assert await planner.enqueue_deduplicated((plan(2, key),)) == 1
    assert await planner.enqueue_deduplicated((plan(2, key),)) == 0
    async with f() as db, db.begin():
        row = await db.scalar(select(ScheduleProfile).where(ScheduleProfile.public_id == key))
        assert row.is_active and await repo._load_profile(db, row) == new
        assert (await repo._load_profile(db, row)).overrides[0].lessons[0].storage_ref == before
        assert (await db.get(OutboxMessage, msg.id)).delivered_at
        delivered = await db.scalar(select(OutboxMessage).where(OutboxMessage.event_key == event))
        delivered.delivered_at = datetime.now(UTC)
        row.name = "Мій розклад"
        row.version += 1
    assert (await repo.sync_school_timetable(uid, first, 2, yes))["status"] == "preserved"
    assert (await repo.sync_school_timetable(uid, profile(data, today, uuid4().hex), None, yes))[
        "status"
    ] == "preserved"
    await engine.dispose()
    print(
        "PASS rollback, concurrent import, stable repeat, date updates, manual edit, active profile"
    )


if __name__ == "__main__":
    if os.environ.get("ISOLATED_SCHOOL_DB") != "1" or not os.path.exists("/.dockerenv"):
        raise SystemExit("Requires isolated disposable PostgreSQL in Docker")
    asyncio.run(main())
