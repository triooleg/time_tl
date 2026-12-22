"""Run as a single separate process with HTTPS termination upstream."""

import asyncio
import json
import logging
import os
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from urllib.parse import parse_qs

import httpx
from cryptography.fernet import Fernet
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse

from .journal import NoteSubjects
from .provider import KYIV, ORIGIN, LoginRequired, fetch
from .store import Store, secret

FORM = """<!doctype html><html lang="uk"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Моя школа · Time TL</title>
<style>body{max-width:26rem;margin:8vh auto;padding:1rem;font:18px system-ui;color:#152644}
input,button{display:block;box-sizing:border-box;width:100%;padding:.7rem;
font:inherit;margin:.4rem 0 1rem;border-radius:.6rem;border:1px solid #abc}
button{background:#1748ad;color:white;cursor:pointer}
.proof{display:flex;align-items:center;gap:1rem;flex-wrap:wrap}
.proof button{width:auto;margin:0}
code{font:600 clamp(1rem,5.5vw,1.45rem) monospace;user-select:all;overflow-wrap:anywhere;
background:#eef4ff;padding:.6rem;border-radius:.5rem}</style>
<h1>Моя школа</h1>
<p>Використовуйте код лише зі свого приватного чату Time TL.
Підключайте лише свій учнівський обліковий запис або акаунт дитини, яким маєте право керувати.</p>
<p>Time TL зберігатиме логін і пароль зашифрованими та читатиме розклад і домашні завдання
кожні 30 хвилин. Якщо активного розкладу немає, бот імпортує уроки за датами.
Після відключення копія розкладу залишиться в боті.</p>
<p>Після першого підключення бот автоматично сповіщатиме про домашні завдання,
зміни, нові оцінки, пропуски (Н) та повідомлення вчителів. О 18:00 за Києвом він
нагадає про невиконані завдання на завтра. У налаштуваннях «Моєї школи» можна
змінити час або вимкнути ці сповіщення.</p>
<form method="post" autocomplete="off">
<p>Після підключення адміністратор Time TL бачитиме ім’я з профілю «Моя школа».
Після відключення щоденника ім’я видаляється.</p>
<label>Код з бота<input required name="code" maxlength="40"></label>
<label>Логін<input required name="login" maxlength="256"></label>
<label>Пароль<input required name="password" type="password" maxlength="512"></label>
<button>Отримати код підтвердження</button></form></html>"""


async def watch_notes(
    store: Store, uid: int, generation: str, client: httpx.AsyncClient,
    subjects: NoteSubjects | None = None,
) -> None:
    subjects = subjects or NoteSubjects()

    try:
        for _ in range(29):
            if subjects.paused:
                return
            await asyncio.sleep(60)
            try:
                if not store.update_notes(uid, generation, None):
                    return
                entries = await subjects.read(client)
                if not store.update_notes(uid, generation, entries):
                    return
            except httpx.HTTPStatusError as exc:
                # Login redirect, revoked access or rate limit: wait for the next full sync.
                if exc.response.status_code < 500:
                    logging.getLogger(__name__).warning(
                        "School feedback polling paused (HTTP %s)", exc.response.status_code
                    )
                    return
                logging.getLogger(__name__).warning("School feedback service unavailable")
            except (httpx.RequestError, sqlite3.OperationalError, ValueError, TimeoutError) as exc:
                # Do not discard the whole session on one timeout or malformed response.
                logging.getLogger(__name__).warning(
                    "School feedback poll skipped (%s)", type(exc).__name__
                )
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "School feedback polling paused (%s)", type(exc).__name__
                )
                return
    finally:
        await client.aclose()


async def sync_one(
    store: Store,
    key: Fernet,
    claim: sqlite3.Row,
    watchers: dict[int, asyncio.Task[None]] | None = None,
) -> None:
    session = None
    try:
        uid, login, password = json.loads(key.decrypt(claim["secret"]))
        if uid != claim["uid"]:
            raise ValueError
        async with asyncio.timeout(100):
            account = store.read(uid)
            if account and (account.get("new_link") or account.get("journal_enabled")):
                subjects = NoteSubjects()
                session = httpx.AsyncClient(base_url=ORIGIN, timeout=12, trust_env=False)
                result = await fetch(
                    login,
                    password,
                    datetime.now(KYIV).date(),
                    session=session,
                    subjects=subjects,
                    journal_state=account.get("journal", {}),
                )
            else:
                result = await fetch(login, password, datetime.now(KYIV).date())
    except LoginRequired:
        store.finish(claim, None, "login")
    except Exception:
        # No exceptions, response bodies or account details in external logs.
        store.finish(claim, None, "unavailable")
    else:
        store.finish(claim, result, None)
        if watchers is not None and session is not None and result.get("pupil"):
            # Keep only this pupil's authenticated session in memory during the sync interval.
            for owner in list(watchers):
                if watchers[owner].done():
                    watchers.pop(owner)
            if len(watchers) < 128:
                watchers[uid] = asyncio.create_task(
                    watch_notes(store, uid, claim["generation"], session, subjects)
                )
                session = None
    finally:
        if session is not None:
            await session.aclose()


async def run(store: Store, key: Fernet) -> None:
    watchers: dict[int, asyncio.Task[None]] = {}
    try:
        while True:
            try:
                store.resume_journals()
                break
            except sqlite3.OperationalError:
                await asyncio.sleep(5)
        await run_claims(store, key, watchers)
    finally:
        for task in watchers.values():
            task.cancel()
        await asyncio.gather(*watchers.values(), return_exceptions=True)


async def run_claims(store: Store, key: Fernet, watchers: dict[int, asyncio.Task[None]]) -> None:
    while True:
        try:
            row = store.claim()
            if row:
                prior = watchers.pop(row["uid"], None)
                if prior:
                    prior.cancel()
                    await asyncio.gather(prior, return_exceptions=True)
                await sync_one(store, key, row, watchers)
        except Exception:
            await asyncio.sleep(10)
        else:
            await asyncio.sleep(1 if row else 5)


def create_app() -> FastAPI:
    store = Store(os.environ["SCHOOL_DB"], secret("SCHOOL_CACHE_KEY"))
    key = Fernet(secret("SCHOOL_PASSWORD_KEY"))
    if secret("SCHOOL_CACHE_KEY") == secret("SCHOOL_PASSWORD_KEY"):
        raise ValueError("Use separate school keys")
    origin = os.environ["SCHOOL_ORIGIN"]
    if not origin.startswith("https://") or "/" in origin[8:]:
        raise ValueError("HTTPS origin required")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        store.init()
        task = asyncio.create_task(run(store, key))
        try:
            yield
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    headers = {
        "Cache-Control": "no-store",
        "Referrer-Policy": "same-origin",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
        "frame-ancestors 'none'; form-action 'self'; base-uri 'none'",
    }

    @app.get("/internal/connections")
    def connections(request: Request, names: bool = False) -> list[tuple[int, bool, str]]:
        # Only the private Unix socket, never the public pairing form or TCP.
        if request.client is not None or request.headers.get("host") != "localhost":
            from fastapi import HTTPException

            raise HTTPException(404)
        return store.connection_stats(names)

    @app.get("/school")
    async def form() -> HTMLResponse:
        return HTMLResponse(FORM, headers=headers)

    @app.post("/school")
    async def connect(request: Request) -> HTMLResponse:
        try:
            if (
                request.headers.get("origin") != origin
                or request.headers.get("content-type") != "application/x-www-form-urlencoded"
            ):
                raise ValueError
            raw = bytearray()
            async for chunk in request.stream():
                raw.extend(chunk)
                if len(raw) > 10000:
                    raise ValueError
            data = parse_qs(raw.decode(), strict_parsing=True, max_num_fields=3)
            code, login, password = (
                data["code"][0].strip(),
                data["login"][0].strip(),
                data["password"][0],
            )
            if not login or len(login) > 256 or not password or len(password) > 512:
                raise ValueError
            proof = store.stage(code, login, password, key)
        except (ValueError, KeyError, sqlite3.Error):
            return HTMLResponse(
                "Перевірте поля або отримайте новий код у боті.", 400, headers=headers
            )
        return HTMLResponse(
            "<p>Поверніться до свого приватного чату Time TL. "
            "Надішліть лише цей одноразовий код до завершення 10 хвилин:</p>"
            f"<code>{proof}</code>",
            headers=headers,
        )

    return app
