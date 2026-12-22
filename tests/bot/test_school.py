import asyncio
from datetime import date, datetime
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from aiogram import Bot, Dispatcher
from aiogram.types import CallbackQuery, Chat, Message, Update, User
from cryptography.fernet import Fernet

from time_tl.bot.homework_router import HomeworkUx, build_homework_router
from time_tl.bot.school import render
from time_tl.school import service
from time_tl.school.provider import GRID, KYIV, WEEK, fetch, homework, schedule
from time_tl.school.store import Store, revision

DAY = date(2026, 12, 22)
NOW = datetime(2026, 12, 22, 12, tzinfo=KYIV)
FORM = '<form action="/"><input name="UserName"><input name="Password"></form>'
TABLE = """<table class="table border"><tr><td>23.12.2026, Середа</td></tr>
<tr><td></td><td>Перший</td><td>8:00 - 8:40</td><td></td>
<td>Математика</td><td>teacher</td><td></td></tr></table>"""


def row(n=1):
    return dict(
        Id=n,
        MokiniaiId=3,
        PamokosData="2026-12-22T00:00:00+02:00",
        AtliktiIki="2026-12-23T00:00:00+02:00",
        Dalykas="Математика",
        UzduotiesAprasymas="<p>Приклад 2</p>",
        Failai=[],
    )


def test_dates():
    assert homework(row())["day"] == "2026-12-23"
    assert homework(dict(row(), AtliktiIki=None))["day"] == "2026-12-22"
    assert schedule(TABLE, date(2026, 12, 23)) == [["8:00 - 8:40", "Математика"]]
    with pytest.raises(ValueError):
        schedule(TABLE, DAY)
    assert (
        schedule(
            TABLE.split("<tr><td></td>")[0] + "<tr><td>Немає уроків.</td></tr></table>",
            date(2026, 12, 23),
        )
        == []
    )


@pytest.mark.parametrize("broken", [False, True])
async def test_grid(broken):
    def site(req):
        assert req.url.host == "app.moiashkola.ua"
        if req.url.path == "/":
            if req.method == "POST":
                return httpx.Response(302, headers={"Location": "https://example.org"})
            return httpx.Response(200, text=FORM)
        if req.url.path == GRID:
            skip = int(req.url.params["$skip"])
            data = [row(i + 1) for i in range(30)] if not skip else [row(1 if broken else 31)]
            return httpx.Response(200, json={"@odata.count": 31, "value": data})
        assert req.url.path == WEEK and req.url.params["data"] == "23.12.2026"
        return httpx.Response(200, text=TABLE)

    result = fetch("fixture", "fixture", DAY, httpx.MockTransport(site))
    if broken:
        with pytest.raises(ValueError):
            await result
    else:
        assert len((await result)["items"]) == 31


@pytest.fixture
def store(tmp_path, monkeypatch):
    path = str(tmp_path / "school.db")
    cache = Fernet.generate_key().decode()
    password = Fernet.generate_key().decode()
    for k, v in dict(
        DB=path, CACHE_KEY=cache, PASSWORD_KEY=password, ORIGIN="https://example.org"
    ).items():
        monkeypatch.setenv("SCHOOL_" + k, v)
    s = Store(path, cache)
    s.init()
    return s, Fernet(password)


async def test_pairing_and_sync(store, monkeypatch):
    s, key = store
    code = s.issue(42)
    app = service.create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="https://example.org"
    ) as client:
        fields = dict(code=code, login="fixture", password="fixture-secret")
        assert (await client.post("/school", data=fields)).status_code == 400
        client.headers["Origin"] = "https://example.org"
        response = await client.post("/school", data=fields)
        assert response.status_code == 200 and "fixture" not in response.text
        assert (await client.post("/school", data=fields)).status_code == 400
        proof = response.text.split("<code>")[1].split("<")[0]
    with pytest.raises(ValueError):
        s.confirm(99, proof)
    s.confirm(42, proof)
    with pytest.raises(ValueError):
        s.confirm(42, proof)
    assert s.read(99) is None
    claim = s.claim()
    assert claim and s.claim() is None
    result = {"items": [homework(row())], "lessons": [], "for": "2026-12-23"}
    monkeypatch.setattr(service, "fetch", AsyncMock(return_value=result))
    await service.sync_one(s, key, claim)
    token = revision(result["items"][0])
    for _ in range(2):
        assert s.read(42, "done:" + token)["done"] == [token]
    s.finish(claim, result, None)
    assert s.read(42)["done"] == [token]
    monkeypatch.setattr(service, "fetch", AsyncMock(side_effect=TimeoutError))
    await service.sync_one(s, key, claim)
    assert s.read(42)["error"] == "unavailable" and len(s.read(42)["items"]) == 1
    result["items"][0]["text"] = "edited"
    s.finish(claim, result, None)
    assert not s.read(42)["done"]
    with pytest.raises(ValueError):
        s.read(42, "done:" + token)
    assert b"fixture-secret" not in await asyncio.to_thread(Path(s.path).read_bytes)
    s.unlink(42)
    s.finish(claim, result, None)
    assert s.read(42) is None


def test_display():
    data = dict(
        items=[
            homework(row()),
            homework(dict(row(2), AtliktiIki="2027-01-10", UzduotiesAprasymas="later")),
            homework(
                dict(
                    row(3), AtliktiIki=None, PamokosData="2026-12-23", UzduotiesAprasymas="undated"
                )
            ),
        ],
        lessons=[["8:00 - 8:40", "Математика"]],
        done=[],
        updated=NOW.timestamp(),
        error=None,
    )
    data["for"] = "2026-12-23"
    view = render(data, NOW)
    assert "later" not in view.text and "undated" in view.text and "Приклад 2" in view.text
    assert "8:00" in view.text and "Без строку" in view.text
    assert "Приклад" not in render(data, NOW.replace(day=23)).text
    data["items"][0]["text"] = "я" * 6000
    assert "Далі" in str(render(data, NOW).rows)
    assert len(render(data, NOW, 1).text) < 2000


async def test_private_router(store):
    s, key = store
    ux = HomeworkUx(AsyncMock())
    assert "school:view" in str(ux.menu().rows)
    dp = Dispatcher()
    dp.include_router(build_homework_router(ux))
    bot = Bot("123456:fixture")
    bot.session.make_request = AsyncMock(return_value=True)
    user = User(id=42, is_bot=False, first_name="fixture")
    for uid in [43, 42]:
        msg = Message(message_id=1, date=NOW, chat=Chat(id=uid, type="private"))
        cb = CallbackQuery(
            id="x", from_user=user, chat_instance="x", data="school:link", message=msg
        )
        await dp.feed_update(bot, Update(update_id=uid, callback_query=cb))
        with s.db() as db:
            assert db.execute("SELECT count(*) FROM pairing").fetchone()[0] == int(uid == 42)

    edit = bot.session.make_request.await_args_list[-2].args[1]
    ticket = edit.text.split("хвилин:\n")[1].splitlines()[0]
    proof = s.stage(ticket, "fixture", "fixture", key)
    answer = Message(
        message_id=2, date=NOW, chat=Chat(id=42, type="private"), from_user=user, text=proof
    )
    await dp.feed_update(bot, Update(update_id=44, message=answer))
    assert s.read(42) is not None
    assert s.claim()["uid"] == 42


async def test_reconnect_and_delete(store, monkeypatch):
    from time_tl.bot.school import forget

    s, key = store

    def pair():
        s.confirm(1, s.stage(s.issue(1), "fixture", "fixture", key))
        return s.claim()

    first = pair()
    snapshot = {"items": [homework(row())], "pupil": 7}
    s.finish(first, snapshot, None)
    token = revision(snapshot["items"][0])
    s.read(1, "done:" + token)
    second = pair()
    s.finish(second, None, "login")
    assert s.read(1)["done"] == [token] and s.read(1)["error"] == "reconnect"
    third = pair()
    s.finish(third, dict(snapshot, pupil=8), None)
    assert s.read(1)["pupil"] == 7 and s.read(1)["error"] == "pupil"
    proof = s.stage(s.issue(1), "test", "test", key)
    monkeypatch.delenv("SCHOOL_ORIGIN")
    await forget(1)
    s.finish(third, snapshot, None)
    assert s.read(1) is None
    with pytest.raises(ValueError):
        s.confirm(1, proof)


def test_claim_cadence(store, monkeypatch):
    s, key = store
    clock = [100000]
    monkeypatch.setattr("time_tl.school.store.time.time", lambda: clock[0])
    ticket = s.issue(1)
    clock[0] += 601
    with pytest.raises(ValueError):
        s.stage(ticket, "a", "b", key)
    s.confirm(1, s.stage(s.issue(1), "a", "b", key))
    assert s.claim()
    clock[0] += 1799
    assert not s.claim()
    clock[0] += 1
    assert s.claim()


async def test_ingress(store, monkeypatch):
    from fastapi import FastAPI

    from time_tl.school.ingress import register_school

    db, key = store
    app = FastAPI()
    register_school(app, "https://example.org", "/school/web.sock")
    worker = service.create_app()

    def transport(**kwargs):
        assert kwargs == {"uds": "/school/web.sock"}
        return httpx.ASGITransport(app=worker)

    @worker.middleware("http")
    async def isolated(request, call_next):
        assert "cookie" not in request.headers and "authorization" not in request.headers
        return await call_next(request)

    monkeypatch.setattr(httpx, "AsyncHTTPTransport", transport)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="https://example.org",
        headers={"Cookie": "fixture=example", "Authorization": "fixture"},
    ) as client:
        assert (await client.get("/school")).status_code == 200
        assert (await client.get("/school?test=1")).status_code == 404
        assert (await client.post("/school", data={"code": "test"})).status_code == 403
        for outside in ("null", "https://other.example.org"):
            res = await client.post("/school", data={"code": "demo"}, headers={"Origin": outside})
            assert res.status_code == 403
        client.headers["Origin"] = "https://example.org"
        assert (await client.post("/school", data={"code": "x" * 10001})).status_code == 413
        res = await client.post(
            "/school", data=dict(code=db.issue(42), login="fixture", password="fake")
        )
        assert res.status_code == 200 and "fake" not in res.text
        db.confirm(42, res.text.split("<code>")[1].split("<")[0])
        assert db.claim()["uid"] == 42
