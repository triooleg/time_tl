"""Read lesson marks and teacher notes. Persist only fingerprints and short-lived changes."""

import asyncio
import re
from collections import Counter
from datetime import datetime
from typing import Any

import httpx
from bs4 import BeautifulSoup, Tag

from .store import digest

LESSONS = "/Pamoka/Sarasas"
NOTES = "/Pastabos/Mokiniams"
DIARY = "/Pamoka/MokinioDienynas"


def clean(node: Tag) -> str:
    return " ".join(node.get_text(" ", strip=True).split())


def rows(html: str, headers: list[str]) -> list[Tag]:
    for table in BeautifulSoup(html, "html.parser").select("table"):
        if [clean(x) for x in table.select("th")][: len(headers)] == headers:
            records = [r for r in table.select("tr") if r.find("td")]
            if not records:
                raise ValueError("incomplete table")
            return records
    raise ValueError("unknown school layout")


NO_DETAILS = "Окреме пояснення оцінки недоступне."


def grade_details(html: str, mark: str) -> str:
    matches = set()
    for paragraph in BeautifulSoup(html, "html.parser").select("p"):
        fields = [clean(s) for s in paragraph.select("span")]
        if len(fields) < 4 or len(fields) % 2:
            continue
        labels = {k.rstrip(":").strip(): v for k, v in zip(fields[::2], fields[1::2], strict=True)}
        if labels.get("Оцінка") != mark:
            continue
        description = [
            f"{label}: {labels[label]}"
            for label in ("Тип оцінки", "За що", "Вид роботи", "Коментар", "Опис")
            if labels.get(label)
        ]
        if description:
            matches.add(" · ".join(description)[:380])
    return "📝 " + matches.pop() if len(matches) == 1 else NO_DETAILS


def marks(html: str, details: dict[str, tuple[str, str]] | None = None) -> dict[str, str]:
    result = {}
    lessons = rows(html, ["Дата/урок", "Предмет", "Оцінка", "Тема/домашнє завдання"])
    for lesson in lessons:
        cells = lesson.find_all("td", recursive=False)
        if len(cells) < 4:
            raise ValueError("partial lesson")
        value = clean(cells[2])
        if not value:
            continue
        lesson_id = lesson.select_one("input.pamokosId")
        date_field = cells[0].select_one("span")
        subject = clean(cells[1])
        if not date_field or not lesson_id or not lesson_id.get("value") or not subject:
            raise ValueError("missing lesson")
        when = datetime.strptime(clean(date_field), "%d.%m.%Y")

        topic = ""
        for paragraph in cells[3].select("p"):
            part = paragraph.select_one("span")
            if part and clean(paragraph).startswith("Тема:"):
                topic = clean(part)
        counts: Counter[str] = Counter()
        for mark in re.split(r"\s*[,/]\s*", value):
            if not mark:
                continue
            absent = mark.casefold() in {"н", "n"}
            counts[mark] += 1
            key = digest(f"{lesson_id['value']}|{when.date()}|{subject}|{mark}|{counts[mark]}")
            title = "📌 Відсутність · Н" if absent else f"📊 Оцінка · {mark[:48]}"
            lines = [title, f"📚 {subject[:180]} · {when:%d.%m.%Y}"]
            if not absent:
                lines.append(NO_DETAILS)
                if details is not None:
                    details[key] = (str(lesson_id["value"]), mark)
            if topic:
                lines.append(f"Тема уроку · {topic[:750]}")
            result[key] = "\n".join(lines)
    return result


def notes(html: str) -> dict[str, str]:
    result = {}
    for row in rows(html, ["Дата запису", "Працівник", "Дата уроку", "Тип", "Текст"]):
        cells = [clean(c) for c in row.find_all("td", recursive=False)]
        if len(cells) < 5:
            raise ValueError("partial note")
        posted, author, date, kind, body = cells[:5]
        if not body or not date or date in ("-", "—"):
            continue
        when = datetime.strptime(date, "%d.%m.%Y")
        recorded = datetime.strptime(posted, "%d.%m.%Y %H:%M")
        key = digest(repr((posted, author, date, kind, body)))
        text = re.sub(r"https?://\S+", "[посилання в щоденнику]", body)
        if len(text) > 1500:
            text = text[:1500] + "… Повний текст у щоденнику."
        result[key] = (
            f"💬 Повідомлення вчителя · {kind[:64]}\n"
            f"Урок · {when:%d.%m.%Y}\nЗапис · {recorded:%d.%m.%Y %H:%M}\n\n{text}"
        )
    return result


async def page(client: httpx.AsyncClient, path: str) -> str:
    response = await client.get(path, timeout=5)
    response.raise_for_status()
    return response.text


async def collect_marks(client: httpx.AsyncClient, prior: dict[str, Any]) -> dict[str, str]:
    details: dict[str, tuple[str, str]] = {}
    result = marks(await page(client, LESSONS), details)
    if not prior.get("initialized"):
        return result
    fresh = {k: v for k, v in details.items() if k not in prior.get("seen", {})}
    if not fresh:
        return result
    try:
        async with asyncio.timeout(12):
            diary = BeautifulSoup(await page(client, DIARY), "html.parser")
            # Request only IDs shown as clickable marks in this pupil's authenticated diary.
            links = {
                (str(s["id"]), clean(s)) for s in diary.select("td.pazymio-td span.clickable[id]")
            }
            cache: dict[str, str] = {}
            for key, (lesson, mark) in fresh.items():
                if (lesson, mark) not in links or not re.fullmatch(r"[0-9]{1,20}", lesson):
                    continue
                if lesson not in cache:
                    try:
                        cache[lesson] = await page(client, "/Pamoka/PamokosInfo/" + lesson)
                    except httpx.HTTPError:
                        cache[lesson] = ""
                label = grade_details(cache[lesson], mark)
                result[key] = result[key].replace(NO_DETAILS, label, 1)
    except (httpx.HTTPError, TimeoutError, ValueError):
        pass
    return result


async def collect(client: httpx.AsyncClient, prior: dict[str, Any]) -> dict[str, dict[str, str]]:
    found = {}
    try:
        found["marks"] = await collect_marks(client, prior.get("marks", {}))
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        pass
    try:
        found["notes"] = notes(await page(client, NOTES))
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        pass
    return found


def advance(old: dict[str, Any], fresh: dict[str, dict[str, str]], now: int) -> dict[str, Any]:
    state = {}
    for kind in ("marks", "notes"):
        prior = old.get(kind, {})
        seen = {k: t for k, t in prior.get("seen", {}).items() if t >= now - 90 * 86400}
        pending = {k: v for k, v in prior.get("pending", {}).items() if v["until"] > now}
        if kind in fresh:
            current = fresh[kind]
            pending = {k: v for k, v in pending.items() if k in current}
            if prior.get("initialized"):
                for k, body in current.items():
                    if k not in seen:
                        pending[k] = {"body": body, "until": now + 86400}
            seen.update(dict.fromkeys(current, now))
        state[kind] = dict(
            seen=seen,
            pending=pending,
            ready=kind in fresh,
            initialized=bool(prior.get("initialized") or kind in fresh),
        )
    return state
