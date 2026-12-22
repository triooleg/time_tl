"""Owner-only subscription statistics."""

import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from time_tl.domain.power_outages.models import requires_address_schedule
from time_tl.infrastructure.db.power_map_preferences import decode, matches_address_binding

PAGE_SIZE = 8


async def connections(
    socket: str | None, *, names: bool = False
) -> dict[int, tuple[bool, str]] | None:
    if not socket:
        return None
    try:
        async with httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=socket), trust_env=False, timeout=3
        ) as client:
            response = await client.get(
                "http://localhost/internal/connections", params={"names": int(names)}
            )
            response.raise_for_status()
            data = response.json()
        result = {}
        for uid, notify, name in data:
            if (
                type(uid) is not int
                or uid <= 0
                or type(notify) is not bool
                or not isinstance(name, str)
            ):
                return None
            result[uid] = (notify, name[:140])
        return result
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return None


def power_status(row: dict[str, Any], now: datetime) -> tuple[bool, bool]:
    """Count enabled settings separately from missing address confirmation."""
    if not row["power"]:
        return False, False
    try:
        sub = decode(row["power"], row["id"], allow_address_groups=True)
    except (ValueError, TypeError):
        return False, False
    missing = (
        sub.enabled
        and requires_address_schedule(sub.provider, now.date())
        and not matches_address_binding(row["binding"], sub)
    )
    return sub.enabled, missing


def summarize(
    rows: list[dict[str, Any]], school: dict[int, tuple[bool, str]] | None
) -> dict[str, int | None]:
    now = datetime.now(ZoneInfo("Europe/Kyiv"))
    cutoff = int(time.time()) - 30 * 86400
    counts = dict.fromkeys(
        (
            "active",
            "blocked",
            "school",
            "alerts",
            "lessons",
            "power",
            "power_missing_address",
            "weather",
            "calendar",
            "quiet",
            "school_notices",
        ),
        0,
    )
    for row in rows:
        activity = row["activity"] or {}
        counts["active"] += activity.get("seen", 0) >= cutoff
        counts["blocked"] += activity.get("blocked") is True
        linked = (school or {}).get(row["uid"])
        counts["school"] += linked is not None
        subscriptions = {key: row[key] for key in ("alerts", "lessons", "calendar", "weather")}
        power, missing = power_status(row, now)
        counts["power_missing_address"] += int(missing)
        subscriptions.update(power=power, school_notices=bool(linked and linked[0]))
        for key, enabled in subscriptions.items():
            counts[key] += int(enabled)
        counts["quiet"] += row["configured"] and not any(subscriptions.values())
    return {
        key: None if school is None and key in {"school", "quiet", "school_notices"} else value
        for key, value in counts.items()
    }


PANEL = """
<div id="audience">
  <div class="audience-grid">
    <div><span>Активны за 30 дней</span><strong data-count="active">—</strong></div>
    <div><span>Подключили «Мою школу»</span><strong data-count="school">—</strong></div>
    <div><span>Без уведомлений</span><strong data-count="quiet">—</strong></div>
    <div><span>Заблокировали бота</span><strong data-count="blocked">—</strong></div>
  </div>
  <p id="audience-modes"></p>
  <h3>Уведомления по сервисам</h3>
  <dl class="subscriptions">
    <div><dt>Тревоги</dt><dd data-count="alerts">—</dd></div>
    <div><dt>Начало уроков</dt><dd data-count="lessons">—</dd></div>
    <div><dt>Отключения света · включили</dt><dd data-count="power">—</dd></div>
    <div><dt>Из них ждут привязки адреса</dt><dd data-count="power_missing_address">—</dd></div>
    <div><dt>Погода</dt><dd data-count="weather">—</dd></div>
    <div><dt>Календарь</dt><dd data-count="calendar">—</dd></div>
    <div><dt>ДЗ или дневник</dt><dd data-count="school_notices">—</dd></div>
  </dl>
  <small>Считаем аккаунты с включёнными настройками.
  Для ДТЭК без подтверждённого адреса уведомления не отправляются.
  Один человек может выбрать несколько сервисов.
  В «Без уведомлений» входят только завершившие настройку режима.
  Активность по сообщениям и кнопкам и блокировки по событиям Telegram учитываются с обновления.
  Прочерк означает, что данные недоступны.</small>
  <details id="school-directory">
    <summary>Кто подключил «Мою школу»</summary>
    <p>Имена из профилей «Моєї школи». Это может быть имя родителя или ученика.</p>
    <div role="status"></div><ol></ol>
    <button type="button" data-prev hidden>Назад</button>
    <button type="button" data-next hidden>Далее</button>
  </details>
</div>
"""
