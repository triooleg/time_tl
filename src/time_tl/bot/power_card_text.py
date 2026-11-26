"""Тексты карточки графика. Украинский используется по умолчанию."""

from __future__ import annotations

from .weather_presentation import MONTHS

TEXT = {
    "uk": {
        "tagline": "Твій бот графіків відключень", "group": "Черга",
        "zone": "за київським часом", "intervals": "Відключення за графіком",
        "reference": "Опубліковані години відключень", "possible": "можливе",
        "total": "Усього за графіком", "updated": "Оновлено", "created": "Картку створено",
        "timeline": "Добовий графік", "power": "Без планових відключень",
        "outage": "Відключення за графіком", "unknown": "Немає даних",
        "none": "Відключення не заплановані", "waiting": "Графік ще не опубліковано",
        "unavailable": "Графік поки недоступний", "stale": "Графік застарів. Очікуємо оновлення",
        "emergency": "Діють аварійні відключення",
        "restricted": "Додаткові обмеження можуть змінити час відключень.",
        "dst": "Година зміни часу може мати пропущені або повторені інтервали.",
        "midnight": "24:00 — опівніч наступного дня. Інформація може змінитися.",
        "footer": "Актуальні дані перевіряйте у боті Time TL.",
        "hour": "год", "minute": "хв", "second": "с",
    },
    "en": {
        "tagline": "Your outage schedule bot", "group": "Group",
        "zone": "Kyiv time", "intervals": "Scheduled power outages",
        "reference": "Published outage times", "possible": "possible",
        "total": "Total scheduled", "updated": "Updated", "created": "Card created",
        "timeline": "Daily timeline", "power": "No outages scheduled",
        "outage": "Scheduled outage", "unknown": "No data",
        "none": "No power outages are scheduled", "waiting": "Schedule not published yet",
        "unavailable": "Schedule unavailable", "stale": "The schedule is awaiting an update",
        "emergency": "Emergency outages are in effect",
        "restricted": "Additional restrictions may change outage times.",
        "dst": "A clock change can skip or repeat part of the timeline.",
        "midnight": "24:00 is midnight on the next day. The schedule may change.",
        "footer": "Check the Time TL bot for the latest schedule.",
        "hour": "h", "minute": "min", "second": "s",
    },
}
CARD_MONTHS = {
    "uk": MONTHS,
    "en": ("January", "February", "March", "April", "May", "June", "July", "August",
           "September", "October", "November", "December"),
}


def card_language(language: str | None) -> str:
    base = (language or "uk").split("-", 1)[0].lower()
    return base if base in TEXT else "uk"


def duration_label(seconds: int, language: str) -> str:
    units = TEXT[language]
    hours, remainder = divmod(seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    parts = [f"{value} {units[key]}" for key, value in (
        ("hour", hours), ("minute", minutes), ("second", seconds),
    ) if value]
    return " ".join(parts) if parts else f"0 {units['hour']}"
