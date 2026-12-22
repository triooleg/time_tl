"""Read lesson marks and teacher notes. Persist only fingerprints and short-lived changes."""

import asyncio
import re
from collections import Counter
from datetime import datetime
from typing import Any
from unicodedata import normalize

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


def _display(value: str) -> str:
    return re.sub(
        r"(?i)(?:https?://|tg://|www\.|\b(?:[\w-]+\.)+[a-z]{2,63}/)\S+",
        "[посилання в щоденнику]",
        value,
    )


def _name(value: str) -> tuple[str, ...]:
    words = normalize("NFC", value).casefold().replace("’", "'").replace("ʼ", "'").split()
    return tuple(sorted(words))


class NoteSubjects:
    """Bounded to one pupil's authenticated sync and the following minute polls."""

    def __init__(self) -> None:
        self.days: dict[str, dict[tuple[str, ...], set[str]]] = {}
        self.remaining = 4
        self.paused = False

    def add_week(self, html: str) -> None:
        for table in BeautifulSoup(html, "html.parser").select("table.border"):
            lines = table.select("tr")
            if not lines:
                continue
            day = clean(lines[0]).split(",")[0].strip()
            if not re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", day):
                continue
            teachers = self.days.setdefault(day, {})
            for line in lines[1:]:
                cells = [clean(c) for c in line.find_all("td", recursive=False)]
                if len(cells) < 6 or not re.fullmatch(
                    r"\d{1,2}:\d\d\s*[-–]\s*\d{1,2}:\d\d", cells[2]
                ):
                    teachers.clear()
                    break
                teachers.setdefault(_name(cells[5]), set()).add(cells[4])

    def subject(self, day: str, author: str) -> str:
        key = _name(author)
        matches = self.days.get(day, {}).get(key, set())
        if len(key) >= 2 and len(matches) == 1:
            return next(iter(matches))
        return ""

    async def read(self, client: httpx.AsyncClient) -> dict[str, str]:
        from .provider import WEEK

        try:
            html = await page(client, NOTES)
        except httpx.HTTPStatusError as exc:
            self.paused = exc.response.status_code < 500
            raise
        missing: dict[str, None] = {}
        result = notes(html, self, missing)
        if not missing or not self.remaining:
            return result
        # Enrich older notes only when the authenticated timetable contains their exact date.
        try:
            async with asyncio.timeout(6):
                for day in missing:
                    if day in self.days or not self.remaining:
                        continue
                    self.remaining -= 1
                    self.add_week(await page(client, f"{WEEK}?data={day}"))
                    if day not in self.days:
                        self.remaining = 0
                        break
        except httpx.HTTPStatusError as exc:
            self.paused = exc.response.status_code < 500
            self.remaining = 0
        except (httpx.HTTPError, TimeoutError, ValueError):
            self.remaining = 0
        return notes(html, self)


def notes(
    html: str, subjects: NoteSubjects | None = None, missing: dict[str, None] | None = None
) -> dict[str, str]:
    result = {}
    dates: dict[str, datetime] = {}
    for row in rows(html, ["Дата запису", "Працівник", "Дата уроку", "Тип", "Текст"]):
        columns = row.find_all("td", recursive=False)
        cells = [clean(c) for c in columns]
        if len(cells) < 5:
            raise ValueError("partial note")
        posted, author, date, kind, body = cells[:5]
        if not body:
            continue
        lesson = (
            ""
            if date in ("", "-", "—")
            else datetime.strptime(date, "%d.%m.%Y").strftime("Урок · %d.%m.%Y\n")
        )
        recorded = datetime.strptime(posted, "%d.%m.%Y %H:%M")
        key = ("" if lesson else "u") + digest(
            repr((posted, author, date if lesson else "", kind, body))
        )
        dates[key] = recorded
        # The pupil page puts the subject below the full name in the same cell.
        # Keep the original flattened cell above for compatibility with existing keys.
        parts = [
            " ".join(line.split())
            for line in columns[1].get_text("\n").splitlines()
            if line.strip()
        ]
        subject = ""
        if len(parts) == 2 and len(_name(parts[0])) >= 2 and parts[1] not in ("-", "—"):
            author, subject = parts
        if not subject and lesson and subjects and len(_name(author)) >= 2:
            if missing is not None and date not in subjects.days:
                missing[date] = None
            subject = subjects.subject(date, author)
        teacher = author if author not in ("", "-", "—") else "не вказано"
        subject = subject or ("не вдалося визначити" if lesson else "не вказано")
        text = _display(body)
        if len(text) > 1500:
            text = text[:1500] + "… Повний текст у щоденнику."
        result[key] = (
            f"💬 Повідомлення вчителя · {_display(kind)[:64]}\n"
            f"📚 Предмет · {_display(subject)[:180]}\n👤 Від кого · {_display(teacher)[:120]}\n"
            f"{lesson}Запис · {recorded:%d.%m.%Y %H:%M}\n\n{text}"
        )
    return {key: result[key] for key in sorted(result, key=dates.__getitem__, reverse=True)}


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


async def collect(
    client: httpx.AsyncClient, prior: dict[str, Any], subjects: NoteSubjects | None = None
) -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    summary = {}
    for field, path, parser in (("average", AVERAGE, average), ("finals", FINALS, finals)):
        try:
            summary[field] = parser(await page(client, path))
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            pass
    found["summary"] = summary
    try:
        found["marks"] = await collect_marks(client, prior.get("marks", {}))
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        pass
    try:
        found["notes"] = await (subjects or NoteSubjects()).read(client)
    except (httpx.HTTPError, ValueError, TypeError, KeyError):
        pass
    return found


def advance(old: dict[str, Any], fresh: dict[str, dict[str, str]], now: int) -> dict[str, Any]:
    state = {}
    for kind in ("marks", "notes"):
        prior = old.get(kind, {})
        cutoff = now - 90 * 86400
        previous = prior.get("seen", {})
        seen = {k: t for k, t in previous.items() if t >= cutoff}
        # After a long outage the deduplication window no longer covers the diary.
        # Wait for a successful baseline even if the first retry is only partial.
        checked = prior.get("last_success", max(previous.values(), default=now))
        initialized = prior.get("initialized", False) and checked >= cutoff
        pending = {k: v for k, v in prior.get("pending", {}).items() if v["until"] > now}
        if kind in fresh:
            current = fresh[kind]
            pending = {k: v for k, v in pending.items() if k in current}
            if initialized:
                for k, body in current.items():
                    if (
                        kind == "notes"
                        and k.startswith("u")
                        and not prior.get("undated_initialized")
                    ):
                        continue
                    if k not in seen:
                        pending[k] = {"body": body, "until": now + 86400}
            seen.update(dict.fromkeys(current, now))
        state[kind] = dict(
            seen=seen,
            pending=pending,
            ready=kind in fresh,
            undated_initialized=kind == "notes"
            and bool(kind in fresh or prior.get("undated_initialized")),
            initialized=bool(initialized or kind in fresh),
            last_success=now if kind in fresh else checked,
        )
        if kind == "notes":
            # Only the current school page is mirrored, inside the encrypted opt-in snapshot.
            # The list is independent of seen/pending, including the initial baseline.
            if kind in fresh:
                state[kind]["history"] = list(fresh[kind].values())[:100]
                state[kind]["checked"] = now
            elif "history" in prior:
                state[kind]["history"] = prior["history"]
                state[kind]["checked"] = prior.get("checked", 0)
    return state


FINALS = "/PeriodoVertinimas/MokinioVertinimai"
AVERAGE = "/Pamoka/LaikotarpioVidurkiuPalyginimas"


def period(html: str) -> str:
    selected = BeautifulSoup(html, "html.parser").select_one(
        "select[name=laikotarpis] option[selected]"
    )
    return clean(selected)[:60] if selected else ""


def finals(html: str) -> str:
    result = ["🎓 Підсумкові оцінки · " + period(html)]
    for row in rows(
        html, ["Предмет", "Оцінки", "Середній бал", "Виведена оцінка", "Скоригована оцінка"]
    ):
        cells = [clean(c) for c in row.find_all(["th", "td"], recursive=False)]
        if len(cells) != 5 or not cells[0]:
            raise ValueError
        subject, _, mean, grade, corrected = cells
        line = f"📚 {subject[:100]} · {grade[:24] or '—'}"
        if corrected and corrected not in ("—", "-"):
            line += f" → {corrected[:24]} (скориговано)"
        if mean:
            line += f" · сер. {mean[:15]}"
        result.append(line)
    return "\n".join(result)


def average(html: str) -> str:
    # The student menu and comparison table display names in opposite order.
    candidates = BeautifulSoup(html, "html.parser").select(
        "a.nav-link.dropdown-toggle span.clearfix.d-none.d-sm-inline-block"
    )
    menu = [item for item in candidates if len(clean(item).split()) >= 2]
    if len(menu) != 1:
        raise ValueError
    name = sorted(clean(menu[0]).casefold().split())
    if len(name) < 2:
        raise ValueError
    mine = []
    highlighted = 0
    for row in rows(html, ["", "Учень", "Оцінок", "Середній бал"]):
        cells = row.find_all("td", recursive=False)
        if len(cells) != 4:
            raise ValueError
        bold = cells[1].select_one("div.font-weight-bold") is not None
        highlighted += int(bold)
        if sorted(clean(cells[1]).casefold().split()) == name:
            if not bold:
                raise ValueError
            mine.append(clean(cells[3]))
    if highlighted != 1 or len(mine) != 1 or not re.fullmatch(r"\d{1,2}(?:[,.]\d{1,3})?", mine[0]):
        raise ValueError
    return f"📊 Мій середній бал · {period(html)} · {mine[0]}"
