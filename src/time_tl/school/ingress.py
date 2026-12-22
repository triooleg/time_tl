"""Optional public pairing route. Never forward administrator cookies or headers."""

import re
import time
from collections import deque

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

from .service import FORM


def register_school(app: FastAPI, origin: str, socket: str) -> None:
    if not re.fullmatch(r"https://[a-z0-9.-]+", origin) or not socket.startswith("/"):
        raise ValueError("Invalid school endpoint")
    attempts: deque[float] = deque()

    @app.get("/school/style.css")
    async def style() -> Response:
        css = FORM.split("<style>", 1)[1].split("</style>", 1)[0]
        return Response(css, media_type="text/css")

    @app.get("/school/copy.js")
    async def copy_script() -> Response:
        return Response(
            """
const code = document.querySelector('code');
const button = document.querySelector('button');
const feedback = document.querySelector('[role=status]');
button.addEventListener('click', async () => {
    try {
        await navigator.clipboard.writeText(code.textContent);
        feedback.textContent = '✅ Код скопійовано. Вставте його в приватний чат Time TL.';
    } catch {
        const range = document.createRange();
        range.selectNodeContents(code);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
        feedback.textContent = 'Виділіть код і виберіть «Копіювати» або натисніть Ctrl+C.';
    }
});
""",
            media_type="text/javascript",
        )

    @app.api_route("/school", methods=["GET", "POST"])
    async def school(request: Request) -> Response:
        if request.headers.get("host") != origin[8:] or request.url.query:
            return Response(status_code=404)
        if request.method == "GET":
            # The panel's CSP disallows inline CSS.
            return HTMLResponse(
                re.sub(
                    r"<style>.*?</style>",
                    '<link rel="stylesheet" href="/school/style.css">',
                    FORM,
                    flags=re.S,
                )
            )
        mime = "application/x-www-form-urlencoded"
        if request.headers.get("origin") != origin or request.headers.get("content-type") != mime:
            return Response(status_code=403)
        now = time.monotonic()
        while attempts and attempts[0] <= now - 60:
            attempts.popleft()
        if len(attempts) >= 60:
            return Response(status_code=429)
        attempts.append(now)
        raw = bytearray()
        async for chunk in request.stream():
            if len(raw) + len(chunk) > 10000:
                return Response(status_code=413)
            raw.extend(chunk)
        try:
            async with httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(uds=socket), trust_env=False, timeout=4
            ) as client:
                result = await client.post(
                    "http://localhost/school",
                    content=bytes(raw),
                    headers={"Origin": origin, "Content-Type": mime},
                )
        except httpx.HTTPError:
            return PlainTextResponse("Сервіс недоступний. Спробуйте пізніше.", 503)
        proof = re.search(r"<code>([A-Za-z0-9_-]{22})</code>", result.text)
        if result.status_code != 200 or not proof:
            return PlainTextResponse("Перевірте поля або отримайте новий код у боті.", 400)
        return HTMLResponse(
            '<!doctype html><html lang="uk"><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            "<title>Код підтвердження · Time TL</title>"
            '<link rel="stylesheet" href="/school/style.css">'
            '<script defer src="/school/copy.js"></script>'
            "<h1>Код підтвердження</h1>"
            "<p>Надішліть цей код у свій приватний чат із ботом Time TL протягом 10 хвилин.</p>"
            f'<div class="proof"><code>{proof[1]}</code>'
            '<button type="button">📋 Скопіювати код</button></div>'
            '<p role="status" aria-live="polite"></p></html>',
            headers={"Cache-Control": "no-store"},
        )
