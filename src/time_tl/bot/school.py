import asyncio
import os
from datetime import datetime, timedelta
from typing import Any

from time_tl.school.provider import KYIV
from time_tl.school.store import Store, revision, secret

from .models import Button, View

BACK = (Button("⬅️ Домашні завдання", "menu:homework"),)
HOME = (Button("⬅️ Моя школа", "school:view"),)


def enabled() -> bool:
    return bool(
        os.getenv("SCHOOL_DB")
        and (os.getenv("SCHOOL_CACHE_KEY") or os.getenv("SCHOOL_CACHE_KEY_FILE"))
        and os.getenv("SCHOOL_ORIGIN", "").startswith("https://")
    )


def render(data: dict[str, Any] | None, now: datetime, page: int = 0) -> View:
    if data is None:
        return View(
            "🏫 Моя школа\nРозклад і завдання на завтра · перевірка кожні 30 хвилин.\n"
            "Не надсилайте пароль у чат.",
            ((Button("🔗 Підключити", "school:link"),), BACK),
        )
    tomorrow = now.astimezone(KYIV).date() + timedelta(days=1)
    lines = [f"🏫 На завтра · {tomorrow:%d.%m.%Y}"]
    rows: list[tuple[Button, ...]] = []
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
    if data.get("for") != tomorrow.isoformat():
        lines.append("Дані на завтра ще не отримано.")
    else:
        if not data["lessons"]:
            lines.append("У розкладі немає уроків.")
        order = {subject.casefold(): n for n, (_, subject) in enumerate(data["lessons"])}
        items = sorted(
            (x for x in data["items"] if x["day"] == data["for"]),
            key=lambda x: (x["undated"], order.get(x["subject"].casefold(), 999), x["id"]),
        )

        def done(i: dict[str, Any]) -> bool:
            return bool(i["submitted"] or revision(i) in data["done"])

        lines.append(f"✅ Виконано {sum(map(done, items))} з {len(items)}")
        pages: list[tuple[str, tuple[Button, ...]]] = []
        section = ""
        for start, subject in data["lessons"]:
            if len(section) > 850:
                pages.append((section, ()))
                section = ""
            section += f"\n{start} · {subject[:100]}"
        for n, item in enumerate(items, 1):
            label = "Без строку · урок завтра" if item["undated"] else "Здати завтра"
            icon = "📨 Надано" if item["submitted"] else "✅" if done(item) else "⬜"
            title = f"\n\n{icon} {n}. {item['subject'][:100]}\n{label}\n"
            text = item["text"]
            for pos in range(0, len(text), 1250):
                block = title + text[pos : pos + 1250]
                if len(section + block) > 1650:
                    pages.append((section, ()))
                    section = ""
                section += block
            if not item["submitted"]:
                action = "undo" if done(item) else "done"
                caption = "↩️ Повернути" if done(item) else "✅ Виконано"
                pages.append(
                    (
                        section,
                        (Button(f"{caption} · {n}", f"school:{action}:{revision(item)}"),),
                    )
                )
                section = ""
        if section or not pages:
            pages.append((section, ()))
        if not items:
            lines.append("Завдань на завтра в щоденнику немає.")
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
                rows.append((Button(button.label, f"{button.callback_data}:{page}"),))
        nav = []
        if page:
            nav.append(Button("◀️ Назад", f"school:view:{page - 1}"))
        if page + 1 < len(screens):
            nav.append(Button("Далі ▶️", f"school:view:{page + 1}"))
        if nav:
            rows.append(tuple(nav))
    rows.append((Button("🔄 Оновити", "school:view"), Button("⚙️ Підключення", "school:settings")))
    return View("\n".join(lines), tuple(rows + [BACK]))


def build_school_router() -> Any:
    from aiogram import F, Router
    from aiogram.exceptions import TelegramBadRequest
    from aiogram.fsm.context import FSMContext
    from aiogram.fsm.state import State, StatesGroup
    from aiogram.types import CallbackQuery, Message

    from .aiogram_adapter import _answer, _edit

    class Pair(StatesGroup):
        code = State()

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
        await state.clear()
        parts = (call.data or "").split(":")
        action = parts[1]
        try:
            if action == "link":
                code = await asyncio.to_thread(store.issue, uid)
                await state.set_state(Pair.code)
                view = View(
                    f"🔐 Відкрийте {origin}/school\nКод на 10 хвилин:\n{code}\n\n"
                    "Введіть код, логін і пароль на сторінці. Сюди надішліть лише код "
                    "підтвердження зі сторінки. Не надсилайте пароль.\n"
                    "Для зміни учня спершу відключіть попередній акаунт.",
                    (HOME,),
                )
            elif action == "settings":
                view = View(
                    "🏫 Моя школа · перевірка кожні 30 хвилин.\n"
                    "Позначки виконання залишаються у Time TL. Відповіді вчителям не надсилаються.",
                    (
                        (Button("🔗 Підключити повторно", "school:link"),),
                        (Button("Відключити", "school:ask"),),
                        HOME,
                    ),
                )
            elif action == "ask":
                view = View(
                    "Видалити підключення, шкільний розклад, завдання та позначки з Time TL?",
                    ((Button("Так, видалити", "school:unlink"),), HOME),
                )
            else:
                if action == "unlink":
                    await asyncio.to_thread(store.unlink, uid)
                mark = ":".join(parts[1:3]) if action in {"done", "undo"} else ""
                page = int(parts[-1]) if len(parts) > 2 else 0
                data = await asyncio.to_thread(store.read, uid, mark)
                view = render(data, datetime.now(KYIV), page)
        except Exception:
            view = View("Не вдалося оновити список. Відкрийте його ще раз.", (HOME, BACK))
        try:
            await _edit(call, view)
        except TelegramBadRequest as exc:
            if "message is not modified" not in str(exc):
                raise
            await call.answer("Змін немає")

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
