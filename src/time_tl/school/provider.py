"""Read only student-facing pages of Moia Shkola. No cookies leave the client."""

import re
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup

from .journal import NoteSubjects, collect

KYIV = ZoneInfo("Europe/Kyiv")
ORIGIN = "https://app.moiashkola.ua"
GRID = "/odata/NamuDarbaiOData"
WEEK = "/TvarkarascioIrasas/MokinioTvarkarastis"


def school_account_name(page: str) -> str:
    """Only the account dropdown containing the school's sign-out action."""
    soup = BeautifulSoup(page, "html.parser")
    matches = soup.select(
        '.navbar .nav-item.dropdown:has(a[href="/Prisijungimas/Atsijungti"]) '
        '> a.dropdown-toggle > span.clearfix'
    )
    if len(matches) != 1:
        return ""
    value = " ".join(matches[0].get_text(" ", strip=True).split())
    if not 2 <= len(value) <= 140 or not any(c.isalpha() for c in value):
        return ""
    if any(not c.isalpha() and c not in " -’ʼ'." for c in value):
        return ""
    return value


class LoginRequired(Exception):
    pass


def school_date(value: str) -> date:
    dt = datetime.fromisoformat(value)
    return (dt.astimezone(KYIV) if dt.tzinfo else dt).date()


def homework_text(value: str) -> str:
    """Decode section signs only at display time, keeping revision and done flags stable."""
    return re.sub(r"&(?:amp;)*(?:sect|#0*167|#x0*a7);", "§", value, flags=re.I)


def plain(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError
    text = BeautifulSoup(value, "html.parser").get_text(" ", strip=True) if "<" in value else value
    return " ".join(text.split())


def homework(row: dict[str, Any]) -> dict[str, Any]:
    lesson = school_date(row["PamokosData"])
    deadline = row["AtliktiIki"]
    due = school_date(deadline) if deadline is not None else lesson
    subject = plain(row["Dalykas"])
    body = row.get("AdaptuotasNamuDarbas") if row.get("Adaptuotas") else None
    text = plain(body or row["UzduotiesAprasymas"] or "")
    if type(row["Id"]) is not int or row["Id"] <= 0 or not subject:
        raise ValueError
    if row.get("Failai"):
        text += " 📎 Файли у «Моя школа»"
    return dict(
        id=row["Id"],
        subject=subject,
        day=due.isoformat(),
        undated=deadline is None,
        text=text or "Опис дивіться в щоденнику",
        submitted=bool(row.get("NamuDarbuPridavimoData")),
    )


def holiday_ranges(html: str) -> list[list[str]]:
    page = BeautifulSoup(html, "html.parser")
    root = page.select_one("#mainDiv") or page
    if not any(h.get_text(strip=True).casefold() == "дати канікул" for h in root.select("h3")):
        raise ValueError("missing calendar")
    text = " ".join(root.stripped_strings)
    headings = [h for h in root.select("h5") if "канікул" in h.get_text().casefold()]
    if not headings and re.search(r"(?i)немає даних|дані відсутні", text):
        return []
    pairs = re.findall(
        r"(?i)канікули\s+З\s+(\d{2}\.\d{2}\.\d{4})\s+До\s+(\d{2}\.\d{2}\.\d{4})\b",
        text,
    )
    if not pairs or len(pairs) != len(headings):
        raise ValueError("incomplete calendar")
    ranges = set()
    for left, right in pairs:
        start, end = (datetime.strptime(d, "%d.%m.%Y").date() for d in (left, right))
        if not 0 <= (end - start).days <= 120:
            raise ValueError("invalid calendar range")
        ranges.add((start.isoformat(), end.isoformat()))
    return [list(pair) for pair in sorted(ranges)]


def schedule(html: str, day: date, *, breaks: set[str] | None = None) -> list[list[str]]:
    page = BeautifulSoup(html, "html.parser")
    for table in page.select("table.border"):
        rows = table.select("tr")
        if not rows or rows[0].get_text(strip=True).split(",")[0] != day.strftime("%d.%m.%Y"):
            continue
        result = []
        for row in rows[1:]:
            cells = [x.get_text(" ", strip=True) for x in row.select("td")]
            if (
                len(cells) == 1
                and len(rows) == 2
                and re.fullmatch(
                    r"(?:Немає уроків|Уроків немає|"
                    r"(?:Зимові |Весняні |Літні |Осінні )?Канікули)\.?",
                    " ".join(cells[0].split()),
                    flags=re.IGNORECASE,
                )
            ):
                if breaks is not None and "канікули" in cells[0].casefold():
                    breaks.add(day.isoformat())
                return []
            if (
                len(cells) < 5
                or not cells[4]
                or not re.fullmatch(r"\d{1,2}:\d\d\s*[-–]\s*\d{1,2}:\d\d", cells[2])
            ):
                raise ValueError
            result.append([cells[2], cells[4]])
        if result:
            return result
    raise ValueError


async def fetch(
    login: str,
    password: str,
    today: date,
    transport: httpx.AsyncBaseTransport | None = None,
    *,
    session: httpx.AsyncClient | None = None,
    subjects: NoteSubjects | None = None,
    journal_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    async with (
        nullcontext(session)
        if session is not None
        else httpx.AsyncClient(base_url=ORIGIN, transport=transport, timeout=12, trust_env=False)
    ) as client:
        start = await client.get("/")
        start.raise_for_status()
        form = BeautifulSoup(start.text, "html.parser").select_one('form[action="/"]')
        if (
            not form
            or not form.select_one('input[name="UserName"]')
            or not form.select_one('input[name="Password"]')
        ):
            raise ValueError
        fields = {
            str(i["name"]): str(i.get("value", ""))
            for i in form.select('input[type="hidden"][name]')
        }
        response = await client.post("/", data={**fields, "UserName": login, "Password": password})
        if response.status_code in (401, 403) or (
            response.status_code == 200 and 'name="Password"' in response.text
        ):
            raise LoginRequired
        if response.status_code not in (200, 302, 303):
            raise ValueError
        tasks = {}
        assigned = {}
        total = None
        pupil = None
        for offset in range(0, 3000, 30):
            params = {"$format": "json", "$top": "30", "$count": "true", "$skip": str(offset)}
            r = await client.get(
                GRID, params=params, headers={"X-Requested-With": "XMLHttpRequest"}
            )
            if r.status_code in (401, 403) or "Prisijungimas" in r.headers.get("location", ""):
                raise LoginRequired
            r.raise_for_status()
            data = r.json()
            if total is None:
                total = data["@odata.count"]
            values = data["value"]
            if (
                type(total) is not int
                or data["@odata.count"] != total
                or len(values) != min(30, total - offset)
            ):
                raise ValueError
            for row in values:
                if pupil is None:
                    pupil = row["MokiniaiId"]
                if not pupil or row["MokiniaiId"] != pupil or row["Id"] in tasks:
                    raise ValueError
                tasks[row["Id"]] = homework(row)
                assigned[str(row["Id"])] = school_date(row["PamokosData"]).isoformat()
            if len(tasks) == total:
                break
        else:
            raise ValueError
        tomorrow = today + timedelta(days=1)
        week = await client.get(WEEK, params={"data": tomorrow.strftime("%d.%m.%Y")})
        week.raise_for_status()
        breaks: set[str] = set()
        lessons = schedule(week.text, tomorrow, breaks=breaks)
        pages = [week.text]
        try:
            current = schedule(week.text, today, breaks=breaks)
        except ValueError:
            # A week boundary may put the two days on separate timetable pages.
            page = await client.get(WEEK, params={"data": today.strftime("%d.%m.%Y")})
            page.raise_for_status()
            current = schedule(page.text, today, breaks=breaks)
            pages.append(page.text)
        timetable = {today.isoformat(): current, tomorrow.isoformat(): lessons}
        for html in pages:
            for n in range(2, 7):
                target = today + timedelta(days=n)
                if target.isoformat() not in timetable and target.strftime("%d.%m.%Y") in html:
                    try:
                        timetable[target.isoformat()] = schedule(html, target, breaks=breaks)
                    except ValueError:
                        # An incomplete optional day is not a confirmed day off.
                        continue
        if subjects is not None:
            for html in pages:
                subjects.add_week(html)

        calendar = {}
        try:
            holidays = await client.get("/AtostoguDatos", timeout=5)
            holidays.raise_for_status()
            calendar["holiday_ranges"] = holiday_ranges(holidays.text)
        except (httpx.HTTPError, ValueError):
            # Keep the previous validated calendar for this pupil on partial sync.
            pass

        return {
            "school_updates": await collect(client, journal_state, subjects)
            if journal_state is not None and pupil
            else {},
            "pupil": pupil,
            "school_name": school_account_name(week.text),
            "for": tomorrow.isoformat(),
            "lessons": lessons,
            "items": list(tasks.values()),
            "history": True,
            "assigned": assigned,
            "today_lessons": current,
            "timetable": timetable,
            "breaks": sorted(breaks),
            **calendar,
        }
