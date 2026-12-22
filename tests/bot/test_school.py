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
from time_tl.bot.school import picker, render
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
            if not skip:
                data[0]["AtliktiIki"] = "2026-11-01T00:00:00+02:00"
            return httpx.Response(200, json={"@odata.count": 31, "value": data})
        if req.url.path == "/AtostoguDatos":
            return httpx.Response(200, text=HOLIDAYS)
        assert req.url.path == WEEK
        if req.url.params["data"] == "22.12.2026":
            return httpx.Response(200, text=TABLE.replace("23.12.", "22.12."))
        assert req.url.params["data"] == "23.12.2026"
        return httpx.Response(200, text=TABLE)

    result = fetch("fixture", "fixture", DAY, httpx.MockTransport(site))
    if broken:
        with pytest.raises(ValueError):
            await result
    else:
        snapshot = await result
        assert snapshot["holiday_ranges"] == [["2026-12-26", "2027-01-10"]]
        assert len(snapshot["items"]) == 31
        assert snapshot["history"] and snapshot["items"][0]["day"] == "2026-11-01"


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
        assert s.read(42, "done:" + token, "2026-12-23")["done"] == [token]
    s.finish(claim, result, None)
    assert s.read(42)["done"] == [token]
    monkeypatch.setattr(service, "fetch", AsyncMock(side_effect=TimeoutError))
    await service.sync_one(s, key, claim)
    assert s.read(42)["error"] == "unavailable" and len(s.read(42)["items"]) == 1
    result["items"][0]["text"] = "edited"
    s.finish(claim, result, None)
    assert not s.read(42)["done"]
    with pytest.raises(ValueError):
        s.read(42, "done:" + token, "2026-12-23")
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
    assert "later" not in view.text and "undated" not in view.text and "Приклад 2" in view.text
    assert "✅ Готово · 1. Математика" in str(view.rows)
    assert "school:settings" in str(view.rows)
    assert "school:off" not in str(view.rows) and "school:on" not in str(view.rows)
    assert "8:00" in view.text and "Без строку" in str(view.rows)
    assert "undated" in render(data, NOW, undated=True).text
    assert "Приклад" not in render(data, NOW.replace(day=23)).text
    data["items"][0]["text"] = "я" * 6000
    assert "Далі" in str(render(data, NOW).rows)
    assert len(render(data, NOW, 1).text) < 2000


async def test_private_router(store):
    s, key = store
    ux = HomeworkUx(AsyncMock())
    rows = ux.menu().rows
    assert [[b.callback_data for b in row] for row in rows[:3]] == [
        ["school:today", "school:view"],
        ["school:pick"],
        ["school:grades", "school:notes"],
    ]
    assert all(len(row) <= 2 for row in rows)
    assert {"school:settings", "school:link", "hw:add", "hw:list", "menu:home"} <= {
        b.callback_data for row in rows for b in row
    }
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
    s.read(1, "done:" + token, "2026-12-23")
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
        assert res.headers["cache-control"] == "no-store"
        assert "Скопіювати код" in res.text and 'src="/school/copy.js"' in res.text
        js = await client.get("/school/copy.js")
        assert "navigator.clipboard.writeText(code.textContent)" in js.text
        assert "selectNodeContents" in js.text
        db.confirm(42, res.text.split("<code>")[1].split("<")[0])
        assert db.claim()["uid"] == 42


def test_school_calendar():
    leap = picker(date(2028, 2, 1), DAY)
    assert "Лютий 2028" in leap.text
    assert "school:day:20280229:0" in str(leap.rows)
    assert "school:day:20280230" not in str(leap.rows)
    assert "school:pick:20270101" in str(picker(DAY, DAY).rows)
    assert "school:pick:20261201" in str(picker(date(2027, 1, 1), DAY).rows)


def test_school_dates():
    old = date(2026, 12, 21)
    data = dict(items=[], done=[], updated=NOW.timestamp(), error=None, lessons=[["8:00", "Other"]])
    assert "ще не отримано" in render(data, NOW, selected=old).text
    data["for"] = "2026-12-23"
    assert "Історія ще не завантажена" in render(data, NOW, selected=old).text
    data["history"] = True
    assert "не знайдено" in render(data, NOW, selected=old).text
    data["items"] = [homework(row()), dict(homework(row(2)), day=old.isoformat(), text="a" * 2300)]
    first = render(data, NOW, selected=old)
    assert "school:day:20261221:1" in str(first.rows)
    last = render(data, NOW, 1, old)
    assert "Other" not in last.text and "Приклад" not in last.text
    assert "21.12.2026" in last.text and ":20261221:1" in str(last.rows)
    assert all(len(b.callback_data.encode()) <= 64 for r in last.rows for b in r)


async def test_school_day_callbacks(store):
    s, key = store
    s.confirm(42, s.stage(s.issue(42), "fixture", "fixture", key))
    ux = HomeworkUx(AsyncMock())
    assert "school:link" in str(ux.menu().rows) and "school:pick" in str(ux.menu().rows)
    dp = Dispatcher()
    dp.include_router(build_homework_router(ux))
    bot = Bot("123456:fixture")
    bot.session.make_request = AsyncMock(return_value=True)
    user = User(id=42, is_bot=False, first_name="fixture")
    msg = Message(message_id=1, date=NOW, chat=Chat(id=42, type="private"))

    async def click(payload):
        cb = CallbackQuery(id="x", from_user=user, chat_instance="x", data=payload, message=msg)
        await dp.feed_update(bot, Update(update_id=1, callback_query=cb))
        return bot.session.make_request.await_args_list[-2].args[1]

    pending = await click("school:settings")
    assert "Чекаємо на першу синхронізацію" in pending.text
    assert "вимкнено" not in pending.text
    task = dict(homework(row()), day="2020-01-08")
    s.finish(
        s.claim(),
        {"pupil": 7, "items": [task], "for": "2020-01-09", "history": True, "lessons": []},
        None,
    )
    settings = await click("school:settings")
    assert "18:00" in settings.text
    assert "Сповіщення про ДЗ · увімкнено" in settings.text
    assert "Оцінки, Н та повідомлення вчителів · увімкнено" in settings.text
    await click("school:journaloff")
    assert "Сповіщення про ДЗ · увімкнено" in (await click("school:on")).text
    assert "Сповіщення про ДЗ · вимкнено" in (await click("school:off")).text
    assert "очікуємо першу перевірку" in (await click("school:journalon")).text
    assert s.read(42)["journal_enabled"]
    await click("school:journaloff")
    assert not s.read(42)["journal_enabled"]
    assert "ГГ:ХХ" in (await click("school:clock")).text
    for value in ("24:01", "19:15"):
        await dp.feed_update(
            bot,
            Update(
                update_id=2,
                message=Message(message_id=2, date=NOW, chat=msg.chat, from_user=user, text=value),
            ),
        )
    assert "19:15" in (await click("school:settings")).text
    calendar = await click("school:pick:20200101")
    assert "Січень 2020" in calendar.text
    screen = await click("school:day:20200108:0")
    assert "Приклад 2" in screen.text
    payload = screen.reply_markup.inline_keyboard[0][0].callback_data
    for invalid in ("20200109:", "", "extra:20200108:"):
        await click(payload.replace("20200108:", invalid))
        assert s.read(42)["done"] == []
    marked = await click(payload)
    assert "↩️ Скасувати · 1. Математика" in marked.reply_markup.inline_keyboard[0][0].text
    assert "08.01.2020" in marked.text and "Виконано 1 з 1" in marked.text
    undone = await click(marked.reply_markup.inline_keyboard[0][0].callback_data)
    assert "Виконано 0 з 1" in undone.text


async def test_notices_after_school(store, monkeypatch):
    from time_tl.school import notices

    s, key = store
    monkeypatch.setattr("time_tl.school.store.time.time", lambda: NOW.timestamp())
    s.confirm(42, s.stage(s.issue(42), "fixture", "fixture", key))
    claim = s.claim()
    task = homework(row())
    other = dict(task, id=2, day="2026-12-29", text="Пізніше")
    data = {
        "items": [task, other],
        "assigned": {"2": "2026-12-22"},
        "for": "2026-12-23",
        "lessons": [],
        "today_lessons": [["11:15 – 12:00", "Math"], ["9:00-9:45", "Art"]],
    }
    s.finish(claim, data, None)
    assert notices.read(42)["notify"]
    s.journal_notifications(42, False)
    s.notifications(42, False)
    assert notices.read(42) is None
    s.notifications(42, True)
    snapshot = notices.read(42)
    assert notices.notice(dict(snapshot, today_lessons=[]), NOW, None) is None
    assert notices.notice(dict(snapshot, updated=NOW.timestamp() - 2200), NOW, None) is None
    assert (
        notices.notice(
            dict(snapshot, updated=NOW.timestamp() - 100), NOW.replace(hour=11, minute=59), None
        )
        is None
    )
    payload, text = notices.notice(snapshot, NOW, None)
    no_deadline = dict(task, id=4, undated=True, text="No deadline")
    legacy = dict(snapshot, items=[task, other, no_deadline])
    assert notices.notice(legacy, NOW, None) == (payload, text)
    assert notices.notice(legacy, NOW, [*payload["keys"], revision(no_deadline)]) is None
    assert "Приклад 2" in text and "Пізніше" not in text and "⬜ Не виконано" in text
    payload["after"] = ""
    assert await notices.current(42, payload, NOW) == text
    assert await notices.current(43, payload, NOW) is None
    assert notices.notice(snapshot, NOW, payload["keys"]) is None
    task["text"] = "Оновлено"
    s.finish(claim, data, None)
    changed = notices.read(42)
    assert await notices.current(42, payload, NOW) is None
    delta, body = notices.notice(changed, NOW, payload["keys"])
    assert "Оновлено" in body and "Пізніше" not in body
    assert notices.notice(changed, NOW, delta["keys"]) is None
    s.notifications(42, False)
    assert notices.read(42) is None
    s.unlink(42)
    assert notices.read(42) is None


def test_school_release_inventory():
    from time_tl.runtime import weather_release

    package = Path(weather_release.__file__).resolve().parents[1]
    files = list(package.rglob("*.py"))
    assert package / "school" / "__init__.py" in files
    for path in files:
        name = path.relative_to(package.parent).as_posix()
        assert weather_release._installed(name) == path.read_bytes(), name


def test_sender_admission_is_separate_from_homework_ui(store, monkeypatch):
    from types import SimpleNamespace

    from time_tl.config import Environment
    from time_tl.runtime.services import _school_delivery_enabled

    settings = SimpleNamespace(
        environment=Environment.PRODUCTION, service_role="sender-worker", homework_enabled=False
    )
    gate = SimpleNamespace(manifest=SimpleNamespace(homework_enabled=True))
    monkeypatch.setenv("SCHOOL_NOTICES", "1")
    assert _school_delivery_enabled(settings, gate)
    assert not _school_delivery_enabled(settings, None)
    gate.manifest.homework_enabled = False
    assert not _school_delivery_enabled(settings, gate)
    gate.manifest.homework_enabled = True
    monkeypatch.setenv("SCHOOL_NOTICES", "0")
    assert not _school_delivery_enabled(settings, gate)


def test_timetable_partial_and_day_off():
    from time_tl.school.timetable import merge_dates, profile

    data = dict(
        today_lessons=[["08:00 – 08:45", "Мова"]],
        lessons=[],
        timetable={"2026-12-24": [["10:00-10:30", "Музика"]]},
    )
    data["for"] = "2026-12-23"
    original = profile(data, DAY, "fixture")
    missing = profile(dict(data, timetable={}), DAY, "fixture")
    assert merge_dates(original, missing) == original
    off = profile(dict(data, timetable={"2026-12-24": []}), DAY, "fixture")
    assert merge_dates(original, off).overrides[-1].day_off
    with pytest.raises(ValueError):
        profile(dict(data, lessons=[["9:00-10:00", "А"], ["9:30-9:50", "Б"]]), DAY, "fixture")


async def test_import_state_ownership_and_freshness(store, monkeypatch):
    from time_tl.school.timetable import sync

    s, key = store
    clock = [int(NOW.timestamp())]
    monkeypatch.setattr("time_tl.school.store.time.time", lambda: clock[0])
    s.confirm(42, s.stage(s.issue(42), "fixture", "fixture", key))
    claim = s.claim()
    data = {
        "items": [],
        "today_lessons": [["8:00-8:40", "Мова"]],
        "lessons": [],
        "for": "2026-12-23",
    }
    s.finish(claim, data, None)
    (entry,) = s.timetable_candidates()
    repo = AsyncMock()
    repo.sync_school_timetable.return_value = {"status": "preserved"}
    await sync(s, repo, entry, DAY)
    s.finish(claim, data, None)
    await sync(s, repo, entry, DAY)
    assert repo.sync_school_timetable.await_count == 1
    clock[0] += 2101
    assert s.timetable_state(*entry) is None
    clock[0] -= 2102
    assert s.timetable_candidates() == []
    clock[0] += 1
    s.unlink(42)
    assert s.timetable_state(*entry) is None


async def test_school_reminder(store, monkeypatch):
    from time_tl.school import notices

    s, key = store
    now = NOW.replace(hour=18)
    monkeypatch.setattr("time_tl.school.store.time.time", lambda: now.timestamp() - 60)
    s.confirm(42, s.stage(s.issue(42), "fixture", "fixture", key))
    claim = s.claim()
    tasks = [dict(homework(row(i)), text=f"Task{i}") for i in range(1, 6)]
    tasks[1]["submitted"] = True
    tasks[3]["undated"] = True
    tasks[4]["day"] = "2026-12-27"
    data = {"items": tasks, "for": "2026-12-23", "today_lessons": [["08:00-09:00", "Math"]]}
    s.finish(claim, data, None)
    s.notifications(42, True)
    s.read(42, "done:" + revision(tasks[2]), "2026-12-23")
    snapshot = notices.read(42)
    body = notices.notice(snapshot, now, None)[1]
    assert body.count("✅ Виконано") == 2 and "Task5" not in body
    assert notices.reminder(snapshot, now.replace(hour=17, minute=59), None) is None
    payload, body = notices.reminder(snapshot, now, None)
    assert "Task1" in body and body.count("Task") == 1
    assert notices.reminder(snapshot, now, payload["keys"]) is None
    assert notices.reminder(snapshot, now.replace(minute=30), None) is None
    payload["after"] = ""
    assert await notices.current(42, payload, now) == body
    s.reminder(42, "18:10")
    s.finish(claim, data, None)
    assert await notices.current(42, payload, now) is None
    assert notices.reminder(notices.read(42), now.replace(minute=10), None)
    s.read(42, "done:" + revision(tasks[0]), "2026-12-23")
    assert not notices.reminder(notices.read(42), now.replace(minute=10), None)


def test_marks_and_teacher_feedback():
    from time_tl.school.journal import marks, notes

    html = """<table><tr><th>Дата/урок</th><th>Предмет</th><th>Оцінка</th>
    <th>Тема/домашнє завдання</th></tr>
    <tr><input class="pamokosId" value="17"><td><span>22.12.2026</span></td>
    <td>Мова</td><td>8, 8 / н</td><td><p>Тема: <span>Дієслова</span></p>
    <p>Домашнє завдання: <span>Інше</span></p></td></tr></table>"""
    values = marks(html)
    assert len(values) == 3 and sum("Відсутність · Н" in v for v in values.values()) == 1
    assert all("Дієслова" in t and "Інше" not in t for t in values.values())
    messages = notes("""<table><tr><th>Дата запису</th><th>Працівник</th>
    <th>Дата уроку</th><th>Тип</th><th>Текст</th></tr>
    <tr><td>22.12.2026 17:05</td><td>Вчитель</td><td>21.12.2026</td>
    <td>Похвала</td><td>Молодець! https://example.invalid/</td></tr></table>""")
    note = next(iter(messages.values()))
    assert "Молодець!" in note and "21.12.2026" in note and "https" not in note
    with pytest.raises(ValueError):
        marks("<html></html>")
    with pytest.raises(ValueError):
        marks(html.split("</tr>")[0] + "</tr></table>")


async def test_journal_baseline_and_consent(store, monkeypatch):
    from time_tl.school import notices

    s, key = store
    monkeypatch.setattr("time_tl.school.store.time.time", lambda: NOW.timestamp())
    s.confirm(42, s.stage(s.issue(42), "fixture", "fixture", key))
    claim = s.claim()
    data = {"pupil": 7, "items": [], "school_updates": {"marks": {"one": "old"}, "notes": {}}}
    s.finish(claim, data, None)
    assert not s.read(42)["journal"]["marks"]["pending"]
    s.journal_notifications(42, False)
    assert "journal" not in s.read(42)
    s.journal_notifications(42, True)
    s.finish(claim, data, None)
    assert not s.read(42)["journal"]["marks"]["pending"]
    data["school_updates"]["marks"]["two"] = "new"
    s.finish(claim, data, None)
    snap = notices.read(42)
    assert list(snap["journal"]["marks"]["pending"]) == ["two"]
    payload, body = notices.render_slot(snap, NOW, "marks:two", None)
    payload["after"] = ""
    assert body == "new" and "new" not in str(payload)
    assert await notices.current(42, payload, NOW) == "new"
    assert await notices.current(43, payload, NOW) is None
    assert not notices.render_slot(snap, NOW, "marks:two", ["two"])
    s.finish(claim, dict(data, school_updates={}), None)
    assert await notices.current(42, payload, NOW) is None
    s.finish(claim, data, None)
    assert await notices.current(42, payload, NOW) == "new"
    s.journal_notifications(42, False)
    assert await notices.current(42, payload, NOW) is None
    assert "journal" not in s.read(42)


async def test_grade_details_only_for_new_matching_marks():
    from time_tl.school.journal import DIARY, LESSONS, NO_DETAILS, collect_marks, grade_details

    detail = """<p><span>Оцінка:</span><span>8</span><br>
    <span>Тип оцінки:</span><span>Диктант</span></p>"""
    assert grade_details(detail, "7") == NO_DETAILS
    assert grade_details(detail + detail.replace("Диктант", "Тест"), "8") == NO_DETAILS
    requests = []

    def site(req):
        requests.append(req.url.path)
        return httpx.Response(
            200,
            text={
                LESSONS: """<table><tr><th>Дата/урок</th><th>Предмет</th><th>Оцінка</th>
            <th>Тема/домашнє завдання</th></tr>
            <tr><input class="pamokosId" value="17"><td><span>22.12.2026</span></td>
            <td>Мова</td><td>8</td><td><p>Тема: <span>Дієслова</span></p></td></tr></table>""",
                DIARY: (
                    '<table><tr><td class="pazymio-td">'
                    '<span class="clickable" id="17">8</span></td></tr></table>'
                ),
                "/Pamoka/PamokosInfo/17": detail,
            }[req.url.path],
        )

    async with httpx.AsyncClient(
        base_url="https://example.invalid", transport=httpx.MockTransport(site)
    ) as client:
        known = await collect_marks(client, {})
        await collect_marks(client, {"initialized": True, "seen": known})
        assert requests == [LESSONS, LESSONS]
        changes = await collect_marks(client, {"initialized": True})
        assert "Тип оцінки: Диктант" in next(iter(changes.values()))


async def test_private_my_day_checklist(store, monkeypatch):
    from types import SimpleNamespace

    from time_tl.bot.models import View
    from time_tl.bot.my_day import SAFETY_NOTE
    from time_tl.bot.school import with_school_preview

    s, key = store
    monkeypatch.setattr("time_tl.school.store.time.time", lambda: NOW.timestamp())
    s.confirm(42, s.stage(s.issue(42), "test", "fixture", key))
    claim = s.claim()
    items = [dict(homework(row(i)), text=f"Вправа {i}") for i in range(1, 5)]
    items[1]["submitted"] = True
    items[3]["day"] = "2026-12-24"
    data = {"items": items, "for": "2026-12-23"}
    s.finish(claim, data, None)
    s.read(42, "done:" + revision(items[2]), "2026-12-23")
    chat = SimpleNamespace(id=42, type="private")
    original = View("Розклад · уроки\n\n📝 Домашні завдання\n\n" + SAFETY_NOTE)
    view = await with_school_preview(original, 42, chat, NOW)
    assert "⬜ Математика — Вправа 1" in view.text and view.text.count("Вправа") == 1
    assert view.text.index("Розклад") < view.text.index("Вправа") < view.text.index("📝")
    assert view.text.endswith(SAFETY_NOTE)
    assert await with_school_preview(original, 43, chat, NOW) == original
    assert await with_school_preview(original, 42, SimpleNamespace(type="group"), NOW) == original
    assert await with_school_preview(original, 42, chat, NOW.replace(hour=15)) == original
    s.read(42, "done:" + revision(items[0]), "2026-12-23")
    assert await with_school_preview(original, 42, chat, NOW) == original
    items[0].update(undated=True, text="&sect; 12")
    s.finish(claim, data, None)
    view = await with_school_preview(original, 42, chat, NOW)
    assert view == original
    items[0]["undated"] = False
    s.finish(claim, data, None)
    view = await with_school_preview(original, 42, chat, NOW)
    assert "§ 12" in view.text and "&sect;" not in view.text
    items[0]["text"] = "📗" * 3000
    s.finish(claim, data, None)
    view = await with_school_preview(original, 42, chat, NOW)
    assert len(view.text.encode("utf-16-le")) <= 8192 and "📗" in view.text


def test_own_average_and_finals():
    from time_tl.bot.school import grade_view
    from time_tl.school.journal import average, finals

    selector = '<select name="laikotarpis"><option selected>Грудень</option></select>'
    mine = (
        "<tr><td>2</td><td>"
        '<div class="font-weight-bold">Учень Тест</div></td><td>4</td><td>9,25</td></tr>'
    )
    comparison = (
        '<a class="nav-link dropdown-toggle">'
        '<span class="clearfix d-none d-sm-inline-block">Тест Учень</span></a>'
        + selector
        + """<table><tr><th></th><th>Учень</th><th>Оцінок</th><th>Середній бал</th></tr>
    <tr><td>1</td><td>Інший</td><td>5</td><td>11,00</td></tr>"""
        + mine
        + "</table>"
    )
    assert average(comparison) == "📊 Мій середній бал · Грудень · 9,25"
    for wrong in ("", mine + mine, mine.replace("Учень Тест", "Інший Учень")):
        with pytest.raises(ValueError):
            average(comparison.replace(mine, wrong))
    html = (
        selector.replace("Грудень", "1 семестр")
        + """<table><tr><th>Предмет</th><th>Оцінки</th>
    <th>Середній бал</th><th>Виведена оцінка</th><th>Скоригована оцінка</th></tr>"""
        + ("<tr><th>Мова</th><td></td><td>9</td><td>9</td><td>10</td></tr>" * 12)
        + "</table>"
    )
    data = dict(
        journal_enabled=True,
        updated=NOW.timestamp(),
        summary=dict(average=average(comparison), finals=finals(html)),
    )
    view = grade_view(data, 1, NOW)
    assert "1 семестр" in view.text and "9,25" in view.text
    assert view.text.count("9 → 10") == 2
    assert "9,25" not in grade_view(dict(data, journal_enabled=False), 0, NOW).text


def test_undated_notes_update_without_refreshing_homework(store):
    from time_tl.school.journal import notes

    s, key = store
    s.confirm(42, s.stage(s.issue(42), "fixture", "fixture", key))
    claim = s.claim()
    s.finish(claim, dict(pupil=7, items=[]), None)
    s.journal_notifications(42, True)
    gen = claim["generation"]
    assert s.update_notes(42, gen, {})
    before = s.read(42)["updated"]
    entry = notes("""<table><tr><th>Дата запису</th><th>Працівник</th>
    <th>Дата уроку</th><th>Тип</th><th>Текст</th></tr>
    <tr><td>22.12.2026 17:05</td><td>Вчитель</td><td>—</td>
    <td>Похвала</td><td>Молодець!</td></tr></table>""")
    from time_tl.school.journal import advance

    legacy = {
        "notes": {
            "initialized": True,
            "seen": {"dated": 10},
            "pending": {"dated": {"until": 120, "body": "old"}},
        }
    }
    upgraded = advance(legacy, {"notes": dict(entry, dated="old", new="new")}, 20)
    assert set(upgraded["notes"]["pending"]) == {"dated", "new"}
    assert len(entry) == 1
    for _ in range(2):
        assert s.update_notes(42, gen, entry)
    assert len(s.read(42)["journal"]["notes"]["pending"]) == 1
    assert s.read(42)["updated"] == before
    assert not s.update_notes(42, "wrong", entry)
    s.journal_notifications(42, False)
    assert not s.update_notes(42, gen, entry)


def test_section_sign_in_cached_tasks():
    from time_tl.school.notices import append_tasks
    from time_tl.school.provider import homework_text
    from time_tl.school.store import revision

    task = dict(text="&sect; 32, № 5", subject="Математика", submitted=False, undated=False)
    before = revision(task)
    lines: list[str] = []
    append_tasks(lines, [task], [before])
    assert "§ 32" in lines[0] and "Виконано" in lines[0]
    assert revision(task) == before
    assert homework_text("§ &#167; &amp;sect; &#xA7; &lt;") == "§ § § § &lt;"


async def test_minute_poll_pauses_on_opt_out(store, monkeypatch):
    import httpx

    from time_tl.school import service
    from time_tl.school.journal import NOTES
    from time_tl.school.provider import ORIGIN

    s, key = store
    s.confirm(42, s.stage(s.issue(42), "fixture", "fixture", key))
    claim = s.claim()
    s.finish(claim, dict(pupil=7, items=[]), None)
    s.journal_notifications(42, True)
    s.update_notes(42, claim["generation"], {})
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if len(calls) == 1:
            raise httpx.ReadTimeout("private request")
        return httpx.Response(
            200,
            text="""<table><tr><th>Дата запису</th><th>Працівник</th>
        <th>Дата уроку</th><th>Тип</th><th>Текст</th></tr>
        <tr><td>22.12.2026 17:05</td><td>Вчитель</td><td></td>
        <td>Похвала</td><td>Молодець!</td></tr></table>""",
        )

    async def tick(seconds):
        assert seconds == 60
        if len(calls) == 3:
            assert len(s.read(42)["journal"]["notes"]["pending"]) == 1
            s.journal_notifications(42, False)

    monkeypatch.setattr(service.asyncio, "sleep", tick)
    client = httpx.AsyncClient(base_url=ORIGIN, transport=httpx.MockTransport(respond))
    await service.watch_notes(s, 42, claim["generation"], client)
    assert calls == [NOTES, NOTES, NOTES] and client.is_closed
    assert "journal" not in s.read(42)


def test_premium_card_escapes_and_preserves_actions():
    from time_tl.bot.aiogram_adapter import _card, _markup
    from time_tl.bot.models import Button, View

    original = View(
        "🕐 Мій день · 23.12\n\n⬜ А & Б — § 2 <a>\n\n📌 Без строку виконання",
        ((Button("Завдання", "school:view"),),),
    )
    card = _card(original)
    assert card.parse_mode == "HTML" and card.text.startswith("<b>🕐")
    assert "&amp;" in card.text and "&lt;a&gt;" in card.text
    assert _card(card) == card
    assert _markup(card).inline_keyboard[0][0].callback_data == "school:view"
    assert _card(View("Довільний <текст>")).parse_mode is None


def test_teacher_history_is_private_and_does_not_replay_baseline():
    from time_tl.bot.school import teacher_view
    from time_tl.school.journal import advance, notes

    html = """<table><tr><th>Дата запису</th><th>Працівник</th>
    <th>Дата уроку</th><th>Тип</th><th>Текст</th></tr>
    <tr><td>01.11.2026 08:05</td><td>А</td><td></td><td>Похвала</td><td>Старий</td></tr>
    <tr><td>02.12.2026 09:00</td><td>Б</td><td>02.12.2026</td><td>Зауваження</td><td>Новий</td></tr>
    </table>"""
    stamp = int(NOW.timestamp())
    entries = notes(html)
    state = advance({}, {"notes": entries}, stamp)
    data = dict(journal=state, journal_enabled=True)
    assert "Новий" in teacher_view(data, 0, NOW).text
    assert "Старий" in teacher_view(data, 1, NOW).text
    assert "Старий" not in teacher_view(dict(data, journal_enabled=False), 1, NOW).text
    assert not advance(state, {"notes": entries}, stamp + 60)["notes"]["pending"]
    assert not state["notes"]["pending"]


def test_feedback_restart_and_enable_respect_opt_in_and_cooldown(store, monkeypatch):
    from time_tl.school import store as storage

    s, key = store
    clock = 100000
    monkeypatch.setattr(storage.time, "time", lambda: clock)
    for uid in (42, 43):
        s.confirm(uid, s.stage(s.issue(uid), "fixture", "fixture", key))
        s.finish(s.claim(), dict(pupil=7, items=[]), None)
        s.journal_notifications(uid, False)
    s.journal_notifications(42, True)
    assert s.claim() is None
    clock += 60
    claim = s.claim()
    assert claim["uid"] == 42
    s.finish(claim, dict(pupil=7, items=[]), None)
    clock += 90
    assert s.claim() is None
    s.resume_journals()
    assert s.claim()["uid"] == 42
    assert s.claim() is None


@pytest.mark.parametrize("label", ["Канікули", "Зимові канікули.", "Немає уроків."])
def test_school_break_is_date_specific(label):
    day = date(2026, 12, 23)
    html = TABLE.split("<tr><td></td>")[0] + f"<tr><td>{label}</td></tr></table>"
    breaks = set()
    assert schedule(html, day, breaks=breaks) == []
    assert (day.isoformat() in breaks) == ("канікули" in label.casefold())
    with pytest.raises(ValueError):
        schedule(html, DAY)
    with pytest.raises(ValueError):
        schedule(html.replace(label, "Помилка завантаження"), day)


async def test_school_break_suppresses_homework_and_queued_lesson_only(store, monkeypatch):
    from datetime import timedelta
    from types import SimpleNamespace
    from uuid import uuid4

    from time_tl.infrastructure.db.workers import PostgresSenderRepository
    from time_tl.school import notices

    s, key = store
    now = NOW.replace(hour=18)
    monkeypatch.setattr("time_tl.school.store.time.time", lambda: now.timestamp())
    s.confirm(42, s.stage(s.issue(42), "fixture", "fixture", key))
    data = dict(
        items=[homework(row())],
        today_lessons=[["8:00-8:40", "Math"]],
        done=[],
        holiday_ranges=[[DAY.isoformat(), DAY.isoformat()]],
        timetable={DAY.isoformat(): []},
        updated=now.timestamp(),
        notify=True,
        journal_enabled=True,
        **{"for": "2026-12-23"},
    )
    s.finish(s.claim(), data, None)
    assert await notices.lesson_paused(42, now)
    assert not await notices.lesson_paused(43, now)
    s.notifications(42, True)
    reason = []
    payload = dict(notices.reminder(dict(data, holiday_ranges=[]), now, None)[0], after="")
    assert await notices.current(42, dict(payload, keys=[]), now, holiday_skip=reason) is None
    assert not reason
    assert await notices.current(42, payload, now, holiday_skip=reason) is None
    assert reason == ["school_holiday"]

    from time_tl.application.sender_worker import SenderWorker

    monkeypatch.setenv("SCHOOL_NOTICES", "1")
    record = SimpleNamespace(
        message_id="claimed",
        event_type=notices.KIND,
        payload=dict(payload, telegram_chat_id=42),
        attempts=0,
    )
    repo = SimpleNamespace(
        claim_batch_skip_locked=AsyncMock(return_value=[record]),
        mark_dead=AsyncMock(),
        deliver_if_authorized=AsyncMock(),
    )
    worker = SenderWorker(repository=repo, transport=AsyncMock(), clock=lambda: now)
    assert await worker.run_once(now, sleep=AsyncMock()) == 0
    repo.mark_dead.assert_awaited_once_with("claimed", error_code="school_holiday")
    repo.deliver_if_authorized.assert_not_awaited()
    assert not await notices.lesson_paused(42, now + timedelta(days=1))
    assert notices.notice(data, now, None) is None
    assert notices.notice(data, now, []) is None
    assert notices.reminder(data, now, None) is None
    assert notices.reminder(dict(data, holiday_ranges=[]), now, None)
    assert (
        notices.reminder(dict(data, holiday_ranges=[["2026-12-23", "2026-12-27"]]), now, None)
        is None
    )
    data["journal"] = {
        "notes": {
            "ready": True,
            "pending": {"note": {"until": now.timestamp() + 600, "body": "Похвала"}},
        }
    }
    assert notices.render_slot(data, now, "notes:note", None)[1] == "Похвала"
    session = SimpleNamespace(
        get=AsyncMock(
            return_value=SimpleNamespace(id=uuid4(), telegram_user_id=42, mode="LESSONS_ONLY")
        ),
        execute=AsyncMock(
            return_value=SimpleNamespace(scalar_one_or_none=lambda: SimpleNamespace(version=1))
        ),
    )
    event = SimpleNamespace(
        aggregate_type="schedule",
        aggregate_id=str(uuid4()),
        event_type="LESSON_REMINDER",
        payload={"profile_revision": 1, "starts_at": (now + timedelta(minutes=5)).isoformat()},
    )
    skipped = []
    assert not await PostgresSenderRepository._is_currently_deliverable(
        session, event, authorization_at=now, stale_after=timedelta(minutes=1), holiday_skip=skipped
    )
    assert skipped == ["school_holiday"]


HOLIDAYS = """<h3>Дати канікул</h3><div><h5>ЗИМОВІ КАНІКУЛИ</h5>
<b>З</b> 26.12.2026 До <span>10.01.2027</span></div>"""


def test_calendar_boundaries_and_partial_response():
    from time_tl.school.notices import day_off
    from time_tl.school.provider import holiday_ranges

    calendar = {"holiday_ranges": holiday_ranges(HOLIDAYS)}
    assert not day_off(calendar, date(2026, 12, 25))
    assert day_off(calendar, date(2026, 12, 26))
    assert day_off(calendar, date(2027, 1, 10))
    assert not day_off(calendar, date(2027, 1, 11))
    assert not day_off({"timetable": {"2026-12-27": []}}, date(2026, 12, 27))
    for bad in ("", HOLIDAYS + "<h5>Літні канікули</h5>", HOLIDAYS.replace("2027", "2025")):
        with pytest.raises(ValueError):
            holiday_ranges(bad)


async def test_holiday_cache_survives_partial_sync_then_refreshes(store, monkeypatch):
    from time_tl.school.notices import lesson_paused

    s, key = store
    clock = NOW.timestamp()
    monkeypatch.setattr("time_tl.school.store.time.time", lambda: clock)
    s.confirm(42, s.stage(s.issue(42), "fixture", "fixture", key))
    first = {"items": [], "pupil": 1, "holiday_ranges": [["2026-12-22", "2026-12-31"]]}
    for result, paused in [
        (first, True),
        ({"items": [], "pupil": 1}, True),
        (None, True),
        ({"items": [], "pupil": 1, "holiday_ranges": []}, False),
    ]:
        s.finish(s.claim(), result, None if result else "unavailable")
        assert await lesson_paused(42, NOW) is paused
        clock += 1800


async def test_note_subject_history_and_minute_poll_without_replay():
    from time_tl.bot.school import teacher_view
    from time_tl.school.journal import NOTES, NoteSubjects, advance, notes
    from time_tl.school.provider import ORIGIN, WEEK

    html = """<table><tr><th>Дата запису</th><th>Працівник</th>
    <th>Дата уроку</th><th>Тип</th><th>Текст</th></tr>
    <tr><td>24.12.2026 17:05</td><td>Олена Коваль</td><td>23.12.2026</td>
    <td>Похвала</td><td>Чудово!</td></tr></table>"""
    combined = html.replace("Олена Коваль", "Олена Коваль\r\n      Історія України")
    original = notes(combined.replace("\r\n      ", " "))
    direct = notes(combined, NoteSubjects())
    assert direct.keys() == original.keys()
    card = next(iter(direct.values()))
    assert "👤 Від кого · Олена Коваль\n" in card
    assert "📚 Предмет · Історія України\n" in card
    assert notes(combined.replace("\r\n", "<br>")) == direct
    week = TABLE.replace("teacher", "Коваль Олена")
    calls = []

    def respond(request):
        calls.append(request.url.path)
        if request.url.path == NOTES:
            return httpx.Response(200, text=html)
        assert request.url.params["data"] == "23.12.2026"
        return httpx.Response(200, text=week)

    subjects = NoteSubjects()
    async with httpx.AsyncClient(base_url=ORIGIN, transport=httpx.MockTransport(respond)) as client:
        enriched = await subjects.read(client)
        assert await subjects.read(client) == enriched
    assert calls == [NOTES, WEEK, NOTES]
    key, body = next(iter(enriched.items()))
    assert "Математика" in body and "Олена Коваль" in body
    assert key in notes(html)
    stamp = int(NOW.timestamp())
    baseline = advance({}, {"notes": {key: "old"}}, stamp)
    state = advance(baseline, {"notes": enriched}, stamp + 60)
    assert not state["notes"]["pending"]
    assert body in teacher_view(dict(journal=state, journal_enabled=True), 0, NOW).text
    first = advance(advance({}, {"notes": {}}, stamp), {"notes": enriched}, stamp + 60)
    assert first["notes"]["pending"][key]["body"] == body
    assert "Математика" not in str(notes(html.replace("Олена", "Ольга"), subjects))
    assert "Математика" not in str(notes(html.replace("23.12", "24.12"), subjects))
    subjects.add_week(week.replace("Математика", "Українська мова"))
    assert "не вдалося визначити" in notes(html, subjects)[key]
    assert "не вказано" in str(notes(html.replace("23.12.2026", "—"), subjects))
    assert "Математика" not in str(notes(html, NoteSubjects()))

    def timeout(request):
        if request.url.path == NOTES:
            return httpx.Response(200, text=html)
        raise httpx.ReadTimeout("unavailable")

    async with httpx.AsyncClient(base_url=ORIGIN, transport=httpx.MockTransport(timeout)) as client:
        assert await NoteSubjects().read(client) == notes(html)

    for status in (302, 403, 429):
        def refused(request, code=status):
            if request.url.path == NOTES:
                return httpx.Response(200, text=html)
            return httpx.Response(code)

        session = NoteSubjects()
        transport = httpx.MockTransport(refused)
        async with httpx.AsyncClient(base_url=ORIGIN, transport=transport) as client:
            assert await session.read(client) == notes(html)
        assert session.paused
        session = NoteSubjects()
        transport = httpx.MockTransport(lambda request, code=status: httpx.Response(code))
        async with httpx.AsyncClient(base_url=ORIGIN, transport=transport) as client:
            with pytest.raises(httpx.HTTPStatusError):
                await session.read(client)
        assert session.paused

    private = NoteSubjects()
    private.add_week(week.replace("Математика", "Математика HTTPS://example.invalid/"))
    assert "example.invalid" not in notes(html, private)[key]
    unsafe = html.replace("Олена", "https://example.invalid/")
    unsafe = unsafe.replace("Похвала", "www.test.invalid")
    unsafe = unsafe.replace("Чудово!", "video.example.invalid/path")
    assert ".invalid" not in next(iter(notes(unsafe).values()))


async def test_first_school_sync_defaults_and_reconnect_preserves_choices(store, monkeypatch):
    from time_tl.school import notices, service

    s, key = store
    s.confirm(42, s.stage(s.issue(42), "fixture", "fixture", key))
    claim = s.claim()
    s.finish(claim, None, "unavailable")
    assert notices.read(42) is None
    result = dict(
        pupil=7, items=[], school_updates={"marks": {"m": "old"}, "notes": {"n": "old"}}
    )
    fetch = AsyncMock(return_value=result)
    monkeypatch.setattr(service, "fetch", fetch)
    await service.sync_one(s, key, claim)
    assert fetch.await_args.kwargs["journal_state"] == {}
    data = notices.read(42)
    assert data["journal_enabled"] and data["notify"] and data["reminder_time"] == "18:00"
    assert data["journal"]["notes"]["history"] == ["old"]
    assert all(not group["pending"] for group in data["journal"].values())
    s.notifications(42, False)
    s.journal_notifications(42, False)
    s.reminder(42, "19:15")
    s.confirm(42, s.stage(s.issue(42), "fixture", "fixture", key))
    claim = s.claim()
    await service.sync_one(s, key, claim)
    assert "journal_state" not in fetch.await_args.kwargs
    data = s.read(42)
    assert not data["journal_enabled"] and not data["notify"]
    assert data["reminder_time"] == "19:15" and "journal" not in data
    assert notices.read(42) is None


def test_old_unfinished_link_does_not_inherit_new_defaults(store):
    s, key = store
    s.confirm(42, s.stage(s.issue(42), "fixture", "fixture", key))
    with s.db() as db:
        db.execute("UPDATE account SET snapshot=NULL WHERE uid=42")
    s.finish(s.claim(), dict(pupil=7, items=[]), None)
    assert not s.read(42)["notify"] and not s.read(42)["journal_enabled"]


def test_reconnect_after_long_gap_does_not_replay_notes_and_marks(store, monkeypatch):
    from time_tl.school import store as storage

    s, key = store
    now = 100000
    monkeypatch.setattr(storage.time, "time", lambda: now)
    s.confirm(42, s.stage(s.issue(42), "fixture", "fixture", key))
    updates = {"marks": {"m": "old"}, "notes": {"n": "old"}}
    data = dict(pupil=7, items=[], school_updates=updates)
    s.finish(s.claim(), data, None)
    now += 91 * 86400
    s.confirm(42, s.stage(s.issue(42), "fixture", "fixture", key))
    claim = s.claim()
    s.finish(claim, dict(data, school_updates={}), None)
    for _ in range(2):
        s.finish(claim, data, None)
        assert all(not group["pending"] for group in s.read(42)["journal"].values())
    updates["notes"]["new"] = "today"
    s.finish(claim, data, None)
    assert list(s.read(42)["journal"]["notes"]["pending"]) == ["new"]
