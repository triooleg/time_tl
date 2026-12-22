import time

from cryptography.fernet import Fernet

from time_tl.admin.audience import summarize
from time_tl.school.provider import school_account_name
from time_tl.school.store import Store


def test_name_from_school_account_only():
    menu = """<div class="navbar"><div class="nav-item dropdown">
      <a class="dropdown-toggle"><span class="clearfix">Анна   Петренко</span></a>
      <a href="/Prisijungimas/Atsijungti">Вихід</a></div></div>"""
    assert school_account_name("<span>Учитель</span>" + menu) == "Анна Петренко"
    assert not school_account_name(menu + menu)
    assert not school_account_name(menu.replace("Atsijungti", "Help"))
    assert not school_account_name(menu.replace("Анна   Петренко", "someone@example.org"))


def test_connections_require_success_and_exclude_unlinked(tmp_path):
    store = Store(str(tmp_path / "school.db"), Fernet.generate_key().decode())
    store.init()
    with store.db() as db:
        for uid, stamp in ((123, 10), (456, None)):
            data = store.encode(uid, {"school_name": "Учень", "notify": True})
            db.execute(
                "INSERT INTO account VALUES(?,?,?, ?,0,NULL,'test',NULL)",
                (uid, b"unread", data, stamp),
            )
    assert store.connection_stats() == [(123, True, "")]
    assert store.connection_stats(True) == [(123, True, "Учень")]
    store.unlink(123)
    assert store.connection_stats(True) == []


def test_audience_handles_overlapping_categories_and_missing_school():
    base = dict(
        configured=True,
        activity=None,
        lessons=False,
        weather=False,
        calendar=False,
        power=None,
        alerts=False,
    )
    rows = [
        dict(base, uid=1, alerts=True, weather=True, activity={"seen": int(time.time())}),
        dict(base, uid=2, activity={"blocked": True}),
        dict(base, uid=3, configured=False),
    ]
    result = summarize(rows, {1: (True, "Private"), 4: (True, "Deleted")})
    assert result == dict(
        active=1,
        blocked=1,
        quiet=1,
        school=1,
        school_notices=1,
        weather=1,
        calendar=0,
        alerts=1,
        power=0,
        lessons=0,
    )
    assert summarize(rows, None)["quiet"] is None
    assert summarize(rows, None)["school"] is None


def test_school_directory_is_not_a_public_route(tmp_path, monkeypatch):
    import asyncio

    import httpx

    from time_tl.school.service import create_app

    path = str(tmp_path / "school.db")
    key = Fernet.generate_key().decode()
    monkeypatch.setenv("SCHOOL_DB", path)
    monkeypatch.setenv("SCHOOL_ORIGIN", "https://test.invalid")
    for setting in ("SCHOOL_PASSWORD_KEY", "SCHOOL_CACHE_KEY"):
        monkeypatch.delenv(setting + "_FILE", raising=False)
    monkeypatch.setenv("SCHOOL_PASSWORD_KEY", Fernet.generate_key().decode())
    monkeypatch.setenv("SCHOOL_CACHE_KEY", key)
    app = create_app()
    store = Store(path, key)
    store.init()
    with store.db() as db:
        db.execute(
            "INSERT INTO account VALUES(1,?,?,1,0,NULL,'g',NULL)",
            (b"unread", store.encode(1, {"school_name": "Учень"})),
        )

    async def check():
        for peer in (("127.0.0.1", 8888), None):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app, client=peer), base_url="http://localhost"
            ) as client:
                response = await client.get("/internal/connections?names=1")
                if peer:
                    assert response.status_code == 404
                else:
                    assert response.json() == [[1, False, "Учень"]]
                    assert "Учень" not in (await client.get("/internal/connections")).text

    asyncio.run(check())
