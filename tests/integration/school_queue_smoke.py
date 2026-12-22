import asyncio
import os
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

from cryptography.fernet import Fernet

from time_tl.application.sender_worker import SenderWorker
from time_tl.config import Environment
from time_tl.infrastructure.db.engine import create_engine, create_session_factory
from time_tl.infrastructure.db.models import Base, OutboxMessage, User, WorkerHeartbeat
from time_tl.infrastructure.db.workers import PostgresSenderRepository
from time_tl.runtime.services import _school_delivery_enabled
from time_tl.school import notices as n
from time_tl.school.provider import KYIV
from time_tl.school.store import Store


async def main():
    engine = create_engine("postgresql+asyncpg://postgres@127.0.0.1/postgres")
    f = create_session_factory(engine)
    async with engine.begin() as c:
        await c.run_sync(
            Base.metadata.create_all,
            tables=[User.__table__, OutboxMessage.__table__, WorkerHeartbeat.__table__],
        )
    import secrets

    uid = secrets.randbelow(10000000) + 100
    async with f() as db, db.begin():
        db.add(User(telegram_user_id=uid))
    key = Fernet.generate_key().decode()
    os.environ.update(SCHOOL_DB="/tmp/test.db", SCHOOL_CACHE_KEY=key, SCHOOL_NOTICES="1")
    s = Store("/tmp/test.db", key)
    s.init()
    s.confirm(uid, s.stage(s.issue(uid), "demo", "fixture", Fernet(Fernet.generate_key())))
    now = datetime.now(KYIV)
    day = now.date()
    data = {
        "for": (day + timedelta(days=1)).isoformat(),
        "today_lessons": [["0:00-0:00", "A"]],
        "assigned": {},
        "done": [],
        "items": [
            dict(
                id=1,
                day=(day + timedelta(days=1)).isoformat(),
                subject="Math",
                submitted=False,
                undated=False,
                text="alpha",
            )
        ],
    }
    cl = s.claim()
    s.finish(cl, data, None)
    s.notifications(uid, True)
    enabled = _school_delivery_enabled(
        SimpleNamespace(
            environment=Environment.PRODUCTION, service_role="sender-worker", homework_enabled=False
        ),
        SimpleNamespace(manifest=SimpleNamespace(homework_enabled=True)),
    )
    assert enabled
    s.reminder(uid, (now + timedelta(hours=2)).strftime("%H:%M"))
    tr = AsyncMock()
    for body, expected in [
        ("alpha", 1),
        ("alpha", 0),
        ("changed", 1),
        ("changed", 0),
        ("cancel", 0),
    ]:
        data["items"][0]["text"] = body
        s.finish(cl, data, None)
        now = datetime.now(KYIV)
        await asyncio.gather(n.plan(f, uid, now), n.plan(f, uid, now))
        if body == "cancel":
            s.unlink(uid)
        worker = SenderWorker(
            repository=PostgresSenderRepository(
                f, stale_after_seconds=180, school_notices_enabled=enabled
            ),
            transport=tr,
        )
        if body == "alpha" and expected:
            blocked = SenderWorker(
                repository=PostgresSenderRepository(f, stale_after_seconds=180), transport=tr
            )
            assert not await blocked.run_once(now, sleep=asyncio.sleep)
            await n.plan(f, uid, now)
            with s.db() as db:
                db.execute("UPDATE account SET error=?", ("unavailable",))
            assert not await worker.run_once(now, sleep=asyncio.sleep)
            s.finish(cl, data, None)
            now = datetime.now(KYIV)
            await n.plan(f, uid, now)
        sent = await worker.run_once(now, sleep=asyncio.sleep)
        print(body, sent)
        assert sent == expected
        if body == "changed" and expected:
            s.reminder(uid, now.strftime("%H:%M"))
            await asyncio.gather(n.plan(f, uid, now), n.plan(f, uid, now))
            assert await worker.run_once(now, sleep=asyncio.sleep) == 1
            await n.plan(f, uid, now)
            assert not await worker.run_once(now, sleep=asyncio.sleep)
            s.reminder(uid, (now + timedelta(hours=2)).strftime("%H:%M"))
    assert tr.send.await_count == 3
    assert all(c.args[0].chat_id == uid for c in tr.send.await_args_list)
    from sqlalchemy import select

    s.confirm(uid, s.stage(s.issue(uid), "demo", "fixture", Fernet(Fernet.generate_key())))
    data["items"][0]["text"] = "uncertain"
    s.finish(s.claim(), data, None)
    s.notifications(uid, True)
    now = datetime.now(KYIV)
    await n.plan(f, uid, now)
    async with f() as session, session.begin():
        row = await session.scalar(
            select(OutboxMessage).where(
                OutboxMessage.dead_at.is_(None), OutboxMessage.delivered_at.is_(None)
            )
        )
        assert row
        row.dead_at = row.indeterminate_at = row.dispatch_started_at = now
    await n.plan(f, uid, now)
    assert not await worker.run_once(now, sleep=asyncio.sleep)
    s.notifications(uid, False)
    s.journal_notifications(uid, True)
    with s.db() as db:
        db.execute("UPDATE account SET due=0")
    new_claim = s.claim()
    data["school_updates"] = {"marks": {"old": "baseline"}, "notes": {}}
    s.finish(new_claim, data, None)
    await n.plan(f, uid, datetime.now(KYIV))
    assert not await worker.run_once(datetime.now(KYIV), sleep=asyncio.sleep)
    data["school_updates"] = {
        "marks": {"old": "baseline", "new": "grade", "miss": "absence"},
        "notes": {"one": "comment"},
    }
    for count in (3, 0):
        s.finish(new_claim, data, None)
        now = datetime.now(KYIV)
        await asyncio.gather(n.plan(f, uid, now), n.plan(f, uid, now))
        total = 0
        for _ in range(4):
            total += await worker.run_once(now, sleep=asyncio.sleep)
        assert total == count, (total, count)
    assert tr.send.await_count == 6
    assert all(c.args[0].chat_id == uid for c in tr.send.await_args_list)
    print("PASS journal, reminder, recipient, no duplicates")
    print("PASS disabled temporary-failure retries cancel indeterminate")
    await engine.dispose()


if __name__ == "__main__":
    if os.environ.get("ISOLATED_SCHOOL_DB") != "1" or not os.path.exists("/.dockerenv"):
        raise SystemExit("Requires isolated disposable PostgreSQL in Docker")
    asyncio.run(main())
