import asyncio
import calendar
import os
from datetime import date, datetime, timedelta
from typing import Any

from time_tl.school.provider import KYIV, homework_text
from time_tl.school.store import DEFAULT_REMINDER, Store, revision, secret

from .models import Button, View

BACK = (Button("‹ Завдання", "menu:homework"), Button("🏠 Головне меню", "menu:home"))
HOME = (Button("⬅️ Моя школа", "school:view"),)


def enabled() -> bool:
    return bool(
        os.getenv("SCHOOL_DB")
        and (os.getenv("SCHOOL_CACHE_KEY") or os.getenv("SCHOOL_CACHE_KEY_FILE"))
        and os.getenv("SCHOOL_ORIGIN", "").startswith("https://")
    )


MONTHS = (
    "Січень Лютий Березень Квітень Травень Червень Липень Серпень Вересень Жовтень Листопад Грудень"
).split()


def picker(month: date, today: date) -> View:
    first = month.replace(day=1)
    rows: list[tuple[Button, ...]] = [
        (Button("Сьогодні", f"school:day:{today:%Y%m%d}:0"), Button("Завтра", "school:view")),
        tuple(Button(name, "school:noop") for name in "Пн Вт Ср Чт Пт Сб Нд".split()),
    ]
    for week in calendar.Calendar().monthdayscalendar(first.year, first.month):
        rows.append(
            tuple(
                Button(str(n), f"school:day:{first:%Y%m}{n:02d}:0")
                if n
                else Button("·", "school:noop")
                for n in week
            )
        )
    arrows = []
    for offset, label in ((-1, "◀️"), (32, "▶️")):
        ordinal = first.toordinal() + offset
        if 1 <= ordinal <= date.max.toordinal():
            arrows.append(Button(label, f"school:pick:{date.fromordinal(ordinal):%Y%m}01"))
    return View(
        f"📅 {MONTHS[first.month - 1]} {first.year} · оберіть день",
        tuple(rows + [tuple(arrows), BACK]),
    )


def render(
    data: dict[str, Any] | None,
    now: datetime,
    page: int = 0,
    selected: date | None = None,
    *,
    undated: bool = False,
) -> View:
    if data is None:
        return View(
            "🏫 Моя школа\nЗавдання за датою та розклад на завтра · перевірка кожні 30 хвилин.\n"
            "Не надсилайте пароль у чат.",
            ((Button("🔐 Підключити · логін і пароль", "school:link"),), BACK),
        )
    tomorrow = now.astimezone(KYIV).date() + timedelta(days=1)
    day = selected or tomorrow
    heading = "На завтра" if day == tomorrow else "Завдання"
    if day == now.astimezone(KYIV).date():
        heading = "На сьогодні"
    if undated:
        heading = "Без строку · урок"
    lines = [f"🏫 {heading} · {day:%d.%m.%Y}"]
    route = f"school:{'free' if undated else 'day'}:{day:%Y%m%d}"
    rows: list[tuple[Button, ...]] = []
    status = (data.get("import_state") or {}).get("status")
    if status == "imported":
        lines.append("📚 Розклад із «Моя школа» активний у Time TL.")
    elif status == "preserved":
        lines.append("📚 Ваш розклад залишено без змін.")
    elif status == "limit":
        lines.append("Досягнуто ліміту розкладів. Звільніть місце для імпорту.")
    elif status == "invalid":
        lines.append("⚠️ Не вдалося перевірити розклад. Збережені уроки не змінено.")
    elif status == "waiting":
        lines.append("📚 Чекаємо на публікацію уроків у щоденнику.")
    if data["error"] == "pupil":
        lines.append("⚠️ Учня не підтверджено. Синхронізацію зупинено. Перевірте акаунт.")
    elif data["error"] == "reconnect":
        lines.append("Не вдалося змінити підключення. Залишили попередній акаунт.")
    elif data["error"] == "login":
        lines.append("🔐 Вхід не підтверджено. Підключіть акаунт повторно.")
    elif data["error"] or (data["updated"] and now.timestamp() - data["updated"] > 2100):
        lines.append("⚠️ Дані можуть бути застарілими. Перевірте щоденник.")
    if data["updated"]:
        lines.append(f"Оновлено {datetime.fromtimestamp(data['updated'], KYIV):%d.%m о %H:%M}")
    if not data.get("for") or (day == tomorrow and data["for"] != day.isoformat()):
        lines.append("Дані на цю дату ще не отримано.")
    elif not data.get("history") and day < date.fromisoformat(data["for"]) - timedelta(days=1):
        lines.append("Історія ще не завантажена. Зачекайте наступної синхронізації.")
    else:
        lessons = data["lessons"] if day == tomorrow else []
        if day == tomorrow - timedelta(days=1) and data["for"] == tomorrow.isoformat():
            lessons = data.get("today_lessons", [])
        if day == tomorrow and not lessons:
            lines.append("У розкладі немає уроків.")
        order = {subject.casefold(): n for n, (_, subject) in enumerate(lessons)}
        # Undated records use the lesson date only for browsing. Never treat it as a deadline.
        same_day = [x for x in data["items"] if x["day"] == day.isoformat()]
        if undated:
            lessons = []
            rows.append((Button("‹ За строком здачі", f"school:day:{day:%Y%m%d}:0"),))
        elif any(x["undated"] for x in same_day):
            rows.append(
                (Button(f"📌 Без строку · уроки {day:%d.%m}", f"school:free:{day:%Y%m%d}:0"),)
            )
        items = sorted(
            (x for x in same_day if x["undated"] == undated),
            key=lambda x: (x["undated"], order.get(x["subject"].casefold(), 999), x["id"]),
        )

        def done(i: dict[str, Any]) -> bool:
            return bool(i["submitted"] or revision(i) in data["done"])

        if items:
            lines.insert(1, f"✅ Виконано {sum(map(done, items))} з {len(items)}")
        pages: list[tuple[str, tuple[Button, ...]]] = []
        section = "\n📅 Уроки за щоденником" if lessons else ""
        for start, subject in lessons:
            if len(section) > 850:
                pages.append((section, ()))
                section = ""
            section += f"\n{start} · {subject[:100]}"
        for n, item in enumerate(items, 1):
            label = f"Без строку · урок {day:%d.%m}" if item["undated"] else f"Здати до {day:%d.%m}"
            icon = (
                "📨 Надано"
                if item["submitted"]
                else "✅ Виконано"
                if done(item)
                else "⬜ Не виконано"
            )
            title = f"\n\n{icon} {n}. {item['subject'][:100]}\n{label}\n"
            text = homework_text(item["text"])
            for pos in range(0, len(text), 1250):
                block = title + text[pos : pos + 1250]
                if len(section + block) > 1650:
                    pages.append((section, ()))
                    section = ""
                section += block
            if not item["submitted"]:
                action = "undo" if done(item) else "done"
                caption = "↩️ Скасувати" if done(item) else "✅ Готово"
                subject = " ".join(item["subject"].split())
                if len(subject) > 18:
                    subject = subject[:17].rstrip() + "…"
                pages.append(
                    (
                        section,
                        (
                            Button(
                                f"{caption} · {n}. {subject}", f"school:{action}:{revision(item)}"
                            ),
                        ),
                    )
                )
                section = ""
        if section or not pages:
            pages.append((section, ()))
        if not items:
            lines.append(
                "Завдань без строку для цих уроків немає."
                if undated
                else "У завантаженому щоденнику на цю дату завдань не знайдено."
            )
        # Combine short entries on one screen without exceeding Telegram limits.
        screens: list[list[tuple[str, tuple[Button, ...]]]] = [[]]
        size = 0
        for block, controls in pages:
            if size + len(block) > 1700 or len(screens[-1]) >= 6:
                screens.append([])
                size = 0
            screens[-1].append((block, controls))
            size += len(block)
        page = min(max(0, page), len(screens) - 1)
        for block, controls in screens[page]:
            lines.append(block)
            if controls:
                button = controls[0]
                suffix = ":free" if undated else ""
                rows.append(
                    (Button(button.label, f"{button.callback_data}:{day:%Y%m%d}:{page}{suffix}"),)
                )
        nav = []
        if page:
            nav.append(Button("◀️ Назад", f"{route}:{page - 1}"))
        if page + 1 < len(screens):
            nav.append(Button("Далі ▶️", f"{route}:{page + 1}"))
        if nav:
            lines.append(f"Сторінка {page + 1}/{len(screens)}")
            rows.append(tuple(nav))
    if any(
        (b.callback_data or "").startswith(("school:done:", "school:undo:"))
        for row in rows
        for b in row
    ):
        lines.append("\nПозначки бачиш лише ти. Бот не надсилає відповіді вчителям.")
    rows.append((Button("🎓 Оцінки", "school:grades"), Button("💬 Від учителів", "school:notes")))
    rows.append((Button("📅 Обрати дату", f"school:pick:{day:%Y%m%d}"),))
    rows.append(
        (Button("🔄 Оновити", f"{route}:{page}"), Button("⚙️ Налаштування", "school:settings"))
    )
    return View("\n".join(lines), tuple(rows + [BACK]))


async def with_school_preview(view: View, uid: int, chat: Any, now: datetime) -> View:
    """Add the student's checklist only in their own private chat."""
    from .my_day import SAFETY_NOTE, _compact

    if not enabled() or getattr(chat, "type", None) != "private" or chat.id != uid:
        return view
    if SAFETY_NOTE not in view.text:
        return view

    def read() -> dict[str, Any] | None:
        return Store(os.environ["SCHOOL_DB"], secret("SCHOOL_CACHE_KEY")).read(uid)

    tomorrow = now.astimezone(KYIV).date() + timedelta(days=1)
    try:
        data = await asyncio.wait_for(asyncio.to_thread(read), timeout=0.6)
        if not data:
            return view
        if (
            data.get("error")
            or data.get("for") != tomorrow.isoformat()
            or not 0 <= now.timestamp() - data["updated"] <= 2100
        ):
            return view
        pending = [
            item
            for item in data["items"]
            if item["day"] == tomorrow.isoformat()
            and not item["undated"]
            and not item["submitted"]
            and revision(item) not in data["done"]
        ]
        if not pending:
            return view
        due = len(pending)
        lines = [f"📚 Невиконані на завтра · {tomorrow:%d.%m} ({due})"]
        for task in pending:
            subject = _compact(task["subject"], 80)
            body = _compact(homework_text(task["text"]), 3000)
            lines.append(f"⬜ {subject} — {body}")
    except Exception:
        return view
    # Keep the existing manual task summary and the safety note intact.
    marker = "\n\n📝 Домашні завдання"
    if marker not in view.text:
        marker = "\n\n" + SAFETY_NOTE
    head, sep, tail = view.text.rpartition(marker)
    if not sep:
        return view
    if "📝" in sep:
        sep = "\n\n📝 Додані вручну завдання"
    text = view.text
    for limit in (3000, 600, 240, 100, 48):
        block = "\n\n".join([lines[0], *(_compact(line, limit) for line in lines[1:])])
        candidate = head + "\n\n" + block + sep + tail
        if len(candidate.encode("utf-16-le")) <= 8192:
            text = candidate
            break
    else:
        fixed = head + "\n\n" + lines[0] + sep + tail
        budget = 4096 - len(fixed.encode("utf-16-le")) // 2
        extra = _compact(" · ".join(lines[1:]), budget - 1) if budget > 10 else ""
        candidate = head + "\n\n" + lines[0] + ("\n" + extra if extra else "") + sep + tail
        if len(candidate.encode("utf-16-le")) <= 8192:
            text = candidate
    caption = f"📚 ДЗ на завтра · залишилося {due}"
    button = Button(caption, "school:view")
    return View(text, ((button,), *view.rows), view.parse_mode)


def build_school_router() -> Any:
    from aiogram import F, Router
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.state import State, StatesGroup
    from aiogram.types import CallbackQuery, Message

    from .aiogram_adapter import _answer, _edit

    class Pair(StatesGroup):
        code = State()
        clock = State()

    router = Router(name="school")
    store = Store(os.environ["SCHOOL_DB"], secret("SCHOOL_CACHE_KEY"))
    origin = os.environ["SCHOOL_ORIGIN"]

    @router.callback_query(F.data.startswith("school:"))
    async def handle(call: CallbackQuery, state: FSMContext) -> None:
        uid = call.from_user.id
        if (
            not isinstance(call.message, Message)
            or call.message.chat.type != "private"
            or call.message.chat.id != uid
        ):
            await call.answer("Відкрийте приватний чат з ботом.")
            return
        if call.data == "school:noop":
            await call.answer()
            return
        await state.clear()
        parts = (call.data or "").split(":")
        action = parts[1]
        undated = action == "free" or (
            action in {"done", "undo"} and len(parts) == 6 and parts[-1] == "free"
        )
        if undated and action != "free":
            parts = parts[:-1]
        sizes = {
            "free": (4,),
            "view": (2, 3),
            "today": (2,),
            "on": (2,),
            "off": (2,),
            "pick": (2, 3),
            "day": (4,),
            "done": (5,),
            "undo": (5,),
            "link": (2,),
            "settings": (2,),
            "grades": (2, 3),
            "notes": (2, 3),
            "clock": (2,),
            "journalon": (2,),
            "journaloff": (2,),
            "ask": (2,),
            "unlink": (2,),
        }
        if len(parts) not in sizes.get(action, ()):
            await call.answer("Кнопка застаріла. Відкрийте завдання ще раз.")
            return
        try:
            if action == "pick":
                today = datetime.now(KYIV).date()
                month = datetime.strptime(parts[2], "%Y%m%d").date() if len(parts) > 2 else today
                view = picker(month, today)
            elif action in {"grades", "notes"}:
                data = await asyncio.to_thread(store.read, uid)
                renderer = grade_view if action == "grades" else teacher_view
                view = renderer(data, int(parts[2]) if len(parts) == 3 else 0, datetime.now(KYIV))
            elif action == "link":
                code = await asyncio.to_thread(store.issue, uid)
                await state.set_state(Pair.code)
                view = View(
                    f"🔐 Відкрийте {origin}/school\nКод на 10 хвилин:\n{code}\n\n"
                    "На сторінці введіть код, логін і пароль. Сюди надішліть лише код "
                    "підтвердження зі сторінки. Не надсилайте пароль.\n"
                    "Time TL зберігає зашифровані дані входу та завдання з історією. "
                    "Якщо активного розкладу немає, імпортуємо уроки з щоденника. "
                    "Для зміни учня спершу відключіть попередній акаунт.\n\n"
                    "🔔 Після першого підключення автоматично отримуватимеш ДЗ після "
                    "уроків, зміни, нові оцінки, позначки «Н» та повідомлення вчителів.\n"
                    f"⏰ О {DEFAULT_REMINDER} за Києвом нагадаю про невиконані ДЗ на завтра. "
                    "У налаштуваннях «Моєї школи» можна змінити час або вимкнути сповіщення.",
                    (HOME,),
                )
            elif action in ("settings", "clock", "journalon", "journaloff", "on", "off"):
                if action in ("on", "off"):
                    await asyncio.to_thread(store.notifications, uid, action == "on")
                if action in ("journalon", "journaloff"):
                    await asyncio.to_thread(store.journal_notifications, uid, action == "journalon")
                account = await asyncio.to_thread(store.read, uid)
                if not account or (action == "clock" and not account.get("updated")):
                    await _edit(call, render(account, datetime.now(KYIV)))
                    return
                if account.get("new_link"):
                    status = (
                        "⚠️ Не вдалося завантажити щоденник. Перевір підключення."
                        if account.get("error")
                        else "⏳ Чекаємо на першу синхронізацію."
                    )
                    await _edit(call, View(
                        status + "\nСповіщення про ДЗ, оцінки, Н та повідомлення вчителів "
                        "увімкнуться після успішного підключення.",
                        (
                            (Button("🔄 Оновити", "school:settings"),),
                            (Button("🔗 Підключити повторно", "school:link"),),
                            (Button("Відключити щоденник", "school:ask"),),
                            BACK,
                        ),
                    ))
                    return
                clock = account.get("reminder_time", DEFAULT_REMINDER)
                enabled_label = "увімкнено" if account.get("notify") else "вимкнено"
                journal = account.get("journal_enabled")
                journal_label = "увімкнено" if journal else "вимкнено"
                if journal and not account.get("journal"):
                    journal_label += " · очікуємо першу перевірку"
                elif journal and not all(x["ready"] for x in account["journal"].values()):
                    journal_label += " · частина даних тимчасово недоступна"
                if action == "clock":
                    await state.set_state(Pair.clock)
                    await _edit(
                        call,
                        View(
                            f"⏰ Час нагадування · {clock} за Києвом.\n"
                            "Введіть новий час у форматі ГГ:ХХ, наприклад 19:15.",
                            ((Button("⬅️ Скасувати", "school:settings"),),),
                        ),
                    )
                    return
                view = View(
                    f"🔔 Сповіщення про ДЗ · {enabled_label}\n"
                    f"⏰ Невиконані на завтра · {clock} за Києвом\n"
                    f"📊 Оцінки, Н та повідомлення вчителів · {journal_label}\n"
                    "\nДЗ — це список після уроків, зміни й вечірнє нагадування.\n"
                    "Старі повідомлення можна прочитати в «Від учителів». "
                    "У чат надійдуть лише нові.",
                    (
                        (
                            Button("🔕 Вимкнути сповіщення про ДЗ", "school:off")
                            if account.get("notify")
                            else Button("🔔 Увімкнути сповіщення про ДЗ", "school:on"),
                        ),
                        (
                            Button("🔕 Вимкнути оцінки й повідомлення", "school:journaloff")
                            if journal
                            else Button("🔔 Отримувати оцінки й повідомлення", "school:journalon"),
                        ),
                        (Button(f"⏰ Змінити час · {clock}", "school:clock"),),
                        (Button("🔗 Підключити повторно", "school:link"),),
                        (Button("Відключити щоденник", "school:ask"),),
                        BACK,
                    ),
                )
            elif action == "ask":
                view = View(
                    "Відключити щоденник і видалити завдання та позначки? "
                    "Імпортований розклад залишиться в розділі «Розклад» без оновлень.",
                    ((Button("Так, видалити", "school:unlink"),), HOME),
                )
            else:
                if action == "unlink":
                    await asyncio.to_thread(store.unlink, uid)
                mark = ":".join(parts[1:3]) if action in {"done", "undo"} else ""
                page = int(parts[-1]) if len(parts) > 2 else 0
                selected = datetime.now(KYIV).date() if action == "today" else None
                if action in {"day", "free"} or mark:
                    selected = datetime.strptime(parts[-2], "%Y%m%d").date()
                data = await asyncio.to_thread(
                    store.read, uid, mark, selected.isoformat() if selected else None
                )
                view = render(data, datetime.now(KYIV), page, selected, undated=undated)
        except Exception:
            view = View("Не вдалося оновити список. Відкрийте його ще раз.", (HOME, BACK))
        try:
            await _edit(call, view)
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc):
                raise
            await call.answer("Змін немає")

    @router.message(Pair.clock, F.chat.type == "private", F.text, ~F.text.startswith("/"))
    async def change_clock(message: Message, state: FSMContext) -> None:
        if not message.from_user or message.chat.id != message.from_user.id:
            return
        value = (message.text or "").strip()
        try:
            await asyncio.to_thread(store.reminder, message.chat.id, value)
        except ValueError:
            await message.answer("Перевірте підключення та час. Введіть від 00:00 до 23:59.")
            return
        except Exception:
            await message.answer("Не вдалося зберегти час. Спробуйте пізніше.")
            return
        await state.clear()
        await _answer(
            message,
            View(
                f"✅ Час збережено · {value} за Києвом. "
                "Нагадування надходять, коли сповіщення про ДЗ увімкнено.",
                (HOME,),
            ),
        )

    @router.message(Pair.code, F.chat.type == "private", F.text.regexp(r"^[A-Za-z0-9_-]{22}$"))
    async def confirm(message: Message, state: FSMContext) -> None:
        if not message.from_user or message.chat.id != message.from_user.id:
            return
        try:
            await asyncio.to_thread(store.confirm, message.chat.id, message.text or "")
        except Exception:
            await message.answer("Код не підходить або застарів. Перевірте код.")
            return
        await state.clear()
        await _answer(
            message,
            View("⏳ Перевіряємо доступ до щоденника. Відкрийте список за хвилину.", (HOME,)),
        )

    return router


async def forget(uid: int) -> None:
    path = os.getenv("SCHOOL_DB")
    if path:
        await asyncio.to_thread(Store(path, secret("SCHOOL_CACHE_KEY")).unlink, uid)


def grade_view(data: dict[str, Any] | None, index: int, now: datetime) -> View:
    back = (
        (Button("⚙️ Налаштування", "school:settings"),),
        BACK,
    )
    if not data or not data.get("journal_enabled"):
        return View("Увімкніть оцінки й повідомлення в налаштуваннях «Моя школа».", back)
    if data.get("error") or not 0 <= now.timestamp() - data["updated"] <= 2100:
        return View("Чекаємо на оновлення щоденника.", back)
    summary = data.get("summary", {})
    lines = summary.get("finals", "🎓 Підсумкові оцінки поки недоступні").splitlines()
    pages = max(1, (len(lines) - 1 + 9) // 10)
    if index < 0 or index >= pages:
        raise ValueError
    text = "\n".join(
        [
            summary.get("average", "📊 Середній бал поки недоступний"),
            "",
            lines[0],
            *lines[1 + index * 10 : 11 + index * 10],
        ]
    )
    nav = tuple(
        Button(label, f"school:grades:{i}")
        for label, i in (("‹ Назад", index - 1), ("Далі ›", index + 1))
        if 0 <= i < pages
    )
    if pages > 1:
        text += f"\n\nСторінка {index + 1}/{pages}"
    return View(text, ((nav,) if nav else ()) + back)


def teacher_view(data: dict[str, Any] | None, index: int, now: datetime) -> View:
    back = (
        (Button("⚙️ Налаштування", "school:settings"),),
        BACK,
    )
    title = "💬 Повідомлення вчителів"
    if not data or not data.get("journal_enabled"):
        return View(
            title + "\n\nДля перегляду увімкніть оцінки й повідомлення у «Моя школа».", back
        )
    notes = data.get("journal", {}).get("notes", {})
    if data.get("error") or "history" not in notes:
        return View(title + "\n\nЧекаємо на оновлення розділу «Похвали/Зауваження».", back)
    entries = notes["history"]
    if not entries:
        return View(title + "\n\nУ завантаженому списку немає повідомлень.", back)
    index = max(0, min(index, len(entries) - 1))
    nav = tuple(
        Button(label, f"school:notes:{i}")
        for label, i in (("‹ Новіші", index - 1), ("Старіші ›", index + 1))
        if 0 <= i < len(entries)
    )
    stamp = notes.get("checked", 0)
    status = (
        ""
        if notes.get("ready") and 0 <= now.timestamp() - stamp <= 2100
        else "\n⚠️ Збережена копія · дані можуть бути застарілими."
    )
    return View(
        f"{title} · {index + 1}/{len(entries)}{status}\n\n{entries[index]}",
        ((nav,) if nav else ()) + back,
    )
