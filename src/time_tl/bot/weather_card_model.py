"""Данные погодной карточки из готового почасового прогноза."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from statistics import fmean

from time_tl.domain.weather import ForecastHour, ForecastSnapshot

from .power_card_text import card_language
from .weather_presentation import KYIV, PRECIPITATION_CODE, _weather_code, short_weather_locality

PERIODS = (("morning", 6, 12), ("day", 12, 18), ("evening", 18, 21), ("night", 21, 30))
HOURLY_STEP = timedelta(hours=3)
HOURLY_COUNT = 6
HOUR = timedelta(hours=1)
GUST_LIMIT = 12.0
HAZARDS = ("thunder", "freezing_rain", "hail", "blizzard", "heavy_snow", "heavy_rain", "wind")
STANDARD_CODES = {
    "clearsky": "clear", "fair": "fair", "partlycloudy": "partly", "cloudy": "cloudy",
    "overcast": "overcast", "fog": "fog", "mist": "mist", "drizzle": "drizzle",
    "freezingrain": "freezing_rain", "blizzard": "blizzard", "hail": "hail",
    "windy": "wind",
}


@dataclass(frozen=True)
class Period:
    name: str
    starts: int
    ends: int
    low: float | None
    high: float | None
    wind: float | None
    direction: float | None
    probability: float | None
    condition: str
    partial: bool
    night: bool


@dataclass(frozen=True)
class WeatherCard:
    point: str
    locality: str
    region: str | None
    day: date
    day_label: str
    updated: datetime
    reading: ForecastHour | None
    period: str
    condition: str
    periods: tuple[Period, ...]
    hours: tuple[ForecastHour, ...]
    language: str


def condition(hour: ForecastHour | None, gust_limit: float = GUST_LIMIT) -> str:
    if hour is None:
        return "unknown"
    code = _weather_code(hour)
    match = PRECIPITATION_CODE.fullmatch(code)
    if match:
        strength, kind, showers, thunder = match.groups()
        if thunder:
            return "thunder"
        if kind == "sleet":
            return "sleet"
        if kind == "rain" and showers:
            return "heavy_rain" if strength == "heavy" else "showers"
        return f"{strength}_{kind}" if strength else kind
    if code in STANDARD_CODES and STANDARD_CODES[code] in HAZARDS:
        return STANDARD_CODES[code]
    if hour.wind_gust_ms is not None and hour.wind_gust_ms >= gust_limit:
        return "wind"
    if (hour.snowfall_cm or 0) > 0:
        return "snow"
    return STANDARD_CODES.get(code, "unknown")


def local_hour(day: date, hour: int) -> datetime:
    offset, wall = divmod(hour, 24)
    return datetime.combine(day + timedelta(days=offset), time(wall), KYIV).astimezone(UTC)


def prevailing(directions: list[float]) -> float | None:
    if not directions:
        return None
    angles = [math.radians(value) for value in directions]
    x, y = fmean(map(math.cos, angles)), fmean(map(math.sin, angles))
    return math.degrees(math.atan2(y, x)) % 360 if math.hypot(x, y) > 1e-8 else None


def _period(
    values: tuple[ForecastHour, ...], day: date, spec: tuple[str, int, int], gust: float,
) -> Period:
    name, start, end = spec
    lower, upper = local_hour(day, start), local_hour(day, end)
    hours = [hour for hour in values if lower <= hour.forecast_at < upper]
    temperatures = [hour.temperature_c for hour in hours if hour.temperature_c is not None]
    exact_hours = {lower + index * HOUR for index in range((upper - lower) // HOUR)}
    available = {hour.forecast_at for hour in hours if hour.temperature_c is not None}
    full = exact_hours.issubset(available)
    speeds = [hour.wind_speed_ms for hour in hours if hour.wind_speed_ms is not None]
    direction = prevailing([hour.metrics.wind_from_degrees for hour in hours
                            if hour.metrics.wind_from_degrees is not None])
    chances = [hour.precipitation_probability for hour in hours
               if hour.precipitation_probability is not None]
    weights: dict[str, float] = {}
    for index, hour in enumerate(hours):
        window_end = min(upper, hour.forecast_at + HOUR)
        if index + 1 < len(hours):
            window_end = min(window_end, hours[index + 1].forecast_at)
        key = condition(hour, gust)
        if key != "unknown":
            weights[key] = weights.get(key, 0) + (window_end - hour.forecast_at).total_seconds()
    dominant = next((key for key in HAZARDS if weights.get(key, 0) > 0), None)
    if dominant is None:
        dominant = max(weights, key=weights.__getitem__) if weights else "unknown"
    suffixes = [(hour.weather_code or "").lower() for hour in hours]
    dark = sum(value.endswith("_night") for value in suffixes)
    light = sum(value.endswith("_day") for value in suffixes)
    use_moon = dark > light or (dark == light and name == "night")
    return Period(name, start, end, min(temperatures) if full and temperatures else None,
                  max(temperatures) if full and temperatures else None,
                  fmean(speeds) if speeds else None, direction, max(chances, default=None),
                  dominant, not full, use_moon)


def _time_theme(reading: ForecastHour | None, now: datetime) -> str:
    local = now.astimezone(KYIV)
    phase = next((label for label, start, end in PERIODS if start <= local.hour < end), "night")
    code = (reading.weather_code or "").lower() if reading else ""
    # Суффикс источника отражает освещённость для точки, когда она известна.
    if code.endswith("_night"):
        return "night"
    if code.endswith("_day") and phase == "night":
        return "morning" if local.hour < 6 else "evening"
    return phase


def make_weather_card(
    snapshot: ForecastSnapshot, locality: str, region: str | None, now: datetime, *,
    tomorrow: bool = False, language: str | None = None, gust_limit: float = GUST_LIMIT,
) -> WeatherCard | None:
    if not snapshot.usable(now):
        return None
    today = now.astimezone(KYIV).date()
    day = today + timedelta(days=int(tomorrow))
    start = local_hour(day, 0)
    threshold = start if tomorrow else now
    future: list[ForecastHour] = []
    for hour in snapshot.hours:
        if hour.forecast_at < threshold or hour.temperature_c is None:
            continue
        future.append(hour)
        threshold = hour.forecast_at + HOURLY_STEP
        if len(future) == HOURLY_COUNT:
            break
    readings = [hour for hour in snapshot.hours if hour.temperature_c is not None and (
        start <= hour.forecast_at < local_hour(day, 24) if tomorrow
        else hour.forecast_at <= now < hour.forecast_at + HOUR
    )]
    reading = (readings[0] if tomorrow else readings[-1]) if readings else None
    periods = tuple(_period(snapshot.hours, day, spec, gust_limit) for spec in PERIODS)
    if not (reading or future or any(period.condition != "unknown" for period in periods)):
        return None
    phase_clock = reading.forecast_at if tomorrow and reading else now
    return WeatherCard(
        snapshot.point_id, short_weather_locality(locality), region, day,
        "tomorrow" if tomorrow else "today", snapshot.provider_updated_at, reading,
        _time_theme(reading, phase_clock), condition(reading, gust_limit), periods,
        tuple(future), card_language(language),
    )
