"""Контрольные данные, математика прогноза и локальная отправка PNG."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from aiogram import Bot, Dispatcher, Router
from aiogram.methods import EditMessageText, SendPhoto
from aiogram.types import CallbackQuery, Chat, Message, Update, User
from PIL import Image

from time_tl.bot.weather_card import render_weather_png
from time_tl.bot.weather_card_art import season, temperature_band
from time_tl.bot.weather_card_model import (
    condition,
    local_hour,
    make_weather_card,
    prevailing,
)
from time_tl.bot.weather_router import (
    WeatherContext,
    WeatherUiPreferences,
    WeatherUx,
    build_weather_router,
)
from time_tl.domain.weather import (
    ForecastHour,
    ForecastSnapshot,
    ForecastStatus,
    WeatherMetrics,
    WeatherPoint,
)
from time_tl.infrastructure.db.weather import _previous
from time_tl.infrastructure.weather.met_norway import normalize_met

DAY = date(2026, 11, 26)
NOW = datetime(2026, 11, 26, 6, 10, tzinfo=UTC)
PROVIDER = "MET Norway"
LOCALITY = "Дніпро"
REGION = "Дніпропетровська область"


def control(day=DAY, now=NOW, *, mixed=False, temperature_bias=0, code=None):
    start = local_hour(day, 0)
    temps = {6: 4, 7: 5, 8: 7, 9: 6, 10: 7, 11: 7, 12: 7, 13: 8, 14: 8,
             15: 8, 16: 7, 17: 7, 18: 6, 19: 6, 20: 5, 21: 5, 22: 5, 23: 4}
    hours = []
    for hour in range(42):
        wind = 4 if 12 <= hour < 21 or hour == 8 else 3
        symbol = ("clearsky_day" if hour < 12 else "rain" if hour < 18 else
                  "snow" if hour < 21 else "fog") if mixed else "partlycloudy" + (
            "_day" if 6 <= hour < 18 else "_night"
        )
        hours.append(ForecastHour(
            start + timedelta(hours=hour), temperature_c=temps.get(hour, 4) + temperature_bias,
            feels_like_c=5 + temperature_bias if hour == 8 else None, wind_speed_ms=wind,
            weather_code=code or symbol, cloud_cover_percent=42,
            precipitation_probability=10 if 12 <= hour < 21 else 0,
            metrics=WeatherMetrics(68, 315, 1006.6, 2),
        ))
    return ForecastSnapshot(PROVIDER, "test-point", now, now, now + timedelta(hours=5),
                            tuple(hours), ForecastStatus.FRESH, "https://api.met.no/")


def test_period_bounds_night_and_hourly_control_values():
    card = make_weather_card(control(), LOCALITY, REGION, NOW, language="uk")
    assert card is not None and card.reading.temperature_c == 7
    assert [(p.low, p.high, p.wind, p.probability) for p in card.periods] == [
        (4, 7, pytest.approx(19 / 6), 0), (7, 8, 4, 10), (5, 6, 4, 10), (4, 5, 3, 0),
    ]
    assert [hour.forecast_at for hour in card.hours] == [
        local_hour(DAY, hour) for hour in (9, 12, 15, 18, 21, 24)
    ]
    assert [(p.starts, p.ends) for p in card.periods] == [(6, 12), (12, 18), (18, 21), (21, 30)]
    mixed = make_weather_card(control(mixed=True), LOCALITY, REGION, NOW)
    assert mixed is not None
    assert [p.condition for p in mixed.periods] == ["clear", "rain", "snow", "fog"]
    assert abs(prevailing([350, 10]) % 360) < 1 or abs(prevailing([350, 10]) - 360) < 1
    assert prevailing([0, 180]) is None


@pytest.mark.parametrize(("code", "expected"), [
    ("clearsky_day", "clear"), ("clearsky_night", "clear"), ("fair_day", "fair"),
    ("partlycloudy_day", "partly"), ("cloudy", "cloudy"), ("overcast", "overcast"),
    ("drizzle", "drizzle"), ("lightrain", "light_rain"), ("rain", "rain"),
    ("heavyrain", "heavy_rain"), ("rainshowers_day", "showers"),
    ("rainandthunder", "thunder"), ("lightsnow", "light_snow"), ("snow", "snow"),
    ("heavysnow", "heavy_snow"), ("sleet", "sleet"), ("freezingrain", "freezing_rain"),
    ("fog", "fog"), ("mist", "mist"), ("windy", "wind"), ("blizzard", "blizzard"),
    ("hail", "hail"), ("unsupported_k", "unknown"), (None, "unknown"),
])
def test_known_symbols_and_neutral_unknown(code, expected):
    assert condition(ForecastHour(NOW, temperature_c=-24, weather_code=code)) == expected


def test_hazard_priority_partial_and_stale_without_fake_values():
    full = control()
    hours = tuple(replace(hour, weather_code="rainandthunder")
                  if hour.forecast_at == local_hour(DAY, 8) else hour for hour in full.hours)
    hours = tuple(hour for hour in hours if hour.forecast_at != local_hour(DAY, 7))
    snapshot = replace(full, hours=hours)
    card = make_weather_card(snapshot, LOCALITY, REGION, NOW)
    assert card is not None
    morning = card.periods[0]
    assert morning.condition == "thunder" and morning.partial
    assert morning.low is None and morning.high is None
    assert make_weather_card(replace(snapshot, expires_at=NOW), LOCALITY, REGION, NOW) is None
    assert make_weather_card(replace(snapshot, status=ForecastStatus.PARTIAL),
                             LOCALITY, REGION, NOW) is None


@pytest.mark.parametrize(("day", "night_hours"), [(date(2026, 3, 28), 8), (date(2026, 10, 24), 10)])
def test_night_period_crosses_a_clock_change_without_duplicate_instants(day, night_hours):
    duration = local_hour(day, 30) - local_hour(day, 21)
    assert duration == timedelta(hours=night_hours)
    now = local_hour(day, 20)
    card = make_weather_card(control(day, now), LOCALITY, REGION, now)
    assert card is not None and not card.periods[-1].partial
    assert [hour.forecast_at for hour in card.hours] == sorted({
        hour.forecast_at for hour in card.hours
    })


@pytest.mark.parametrize(("day", "bias", "code", "expected_period"), [
    (date(2026, 7, 26), 22, "clearsky_day", "day"),
    (date(2026, 1, 26), -28, "clearsky_night", "night"),
    (DAY, 0, "heavyrain", "morning"), (DAY, -10, "snow", "morning"),
    (DAY, 0, "sleet", "morning"), (DAY, 0, "fog", "morning"),
])
def test_image_scenarios_and_localization(day, bias, code, expected_period):
    time = local_hour(day, {"day": 15, "night": 22, "morning": 8}[expected_period])
    snapshot = control(day, time, temperature_bias=bias, code=code)
    name = "Дуже довга назва великої територіальної громади " * 4
    card = make_weather_card(snapshot, name, REGION, time, language="en-GB")
    assert card is not None and card.language == "en" and card.period == expected_period
    png = render_weather_png(card)
    with Image.open(BytesIO(png)) as image:
        assert image.mode == "RGB" and image.width == 1080 and image.height > image.width
        image.verify()
    assert temperature_band(-25) == 0 and temperature_band(36) == 7
    assert season(12) == "winter" and season(7) == "summer"


def test_cache_changes_with_new_weather_and_time_of_day():
    reference = control()
    morning = make_weather_card(reference, LOCALITY, REGION, NOW)
    noon = make_weather_card(reference, LOCALITY, REGION, local_hour(DAY, 12))
    changed = make_weather_card(control(mixed=True), LOCALITY, REGION, NOW)
    assert morning is not None and noon is not None and changed is not None
    assert render_weather_png(morning) is render_weather_png(morning)
    assert render_weather_png(morning) != render_weather_png(noon)
    assert render_weather_png(morning) != render_weather_png(changed)


def test_met_optional_metrics_and_existing_hash_stability():
    fields = {"air_temperature": 7, "relative_humidity": 68, "wind_from_direction": 315,
              "air_pressure_at_sea_level": 1006.6, "ultraviolet_index_clear_sky": 2}
    units = {"air_temperature": "celsius", "relative_humidity": "%",
             "wind_from_direction": "degrees", "air_pressure_at_sea_level": "hPa",
             "ultraviolet_index_clear_sky": "1"}
    raw = {"properties": {"meta": {"units": units, "updated_at": NOW.isoformat()},
           "timeseries": [{"time": NOW.isoformat(), "data": {"instant": {"details": fields}}}]}}
    point = WeatherPoint("p1", 48.5, 35)
    expires = NOW + timedelta(hours=1)
    snapshot = normalize_met(json.dumps(raw).encode(), point, NOW, expires)
    assert snapshot.hours[0].metrics == WeatherMetrics(68, 315, 1006.6, 2)
    fields["relative_humidity"] = 10**400
    fields["ultraviolet_index_clear_sky"] = None
    partial = normalize_met(json.dumps(raw).encode(), point, NOW, expires)
    assert partial.status is ForecastStatus.FRESH
    assert partial.hours[0].metrics == WeatherMetrics(None, 315, 1006.6, None)
    assert partial.forecast_hash == snapshot.forecast_hash


@pytest.mark.parametrize("matches", [False, True])
async def test_cached_metrics_are_bound_to_provider_version(matches):
    snapshot = control()
    hour = snapshot.hours[0]
    cached = SimpleNamespace(value={
        "hash": snapshot.forecast_hash, "updated": snapshot.provider_updated_at.isoformat()
        if matches else (NOW - timedelta(days=1)).isoformat(),
        "hours": {hour.forecast_at.isoformat(): {"humidity": 68}},
    })
    row = SimpleNamespace(
        id="snapshot", provider=snapshot.provider, status=snapshot.status.value,
        fetched_at=snapshot.fetched_at, provider_updated_at=snapshot.provider_updated_at,
        expires_at=snapshot.expires_at, forecast_hash=snapshot.forecast_hash,
        source_url=snapshot.source_url, last_modified=None, cache_expires_at=None,
    )
    conn = SimpleNamespace(
        scalar=AsyncMock(return_value=row), get=AsyncMock(return_value=cached),
        execute=AsyncMock(return_value=SimpleNamespace(
            scalars=lambda: SimpleNamespace(all=lambda: [hour]),
        )),
    )
    from uuid import UUID

    result = await _previous(conn, UUID(int=1))
    assert result is not None and result.hours[0].metrics.humidity == (68 if matches else None)


async def test_weather_callback_uploads_png_and_falls_back_on_render_error(monkeypatch):
    port = SimpleNamespace(
        context=AsyncMock(return_value=WeatherContext(LOCALITY, True, "test-point")),
        preferences=AsyncMock(return_value=WeatherUiPreferences(True)),
        snapshot=AsyncMock(return_value=control()),
    )
    ux = WeatherUx(port, clock=lambda: NOW)
    dispatcher, router = Dispatcher(), Router()
    build_weather_router(ux, router=router)
    dispatcher.include_router(router)
    transport = AsyncMock(return_value=True)
    bot = Bot("123456:LOCAL_TEST_ONLY_NOT_REAL", session=transport)
    actor = User(id=1, is_bot=False, first_name="Test", language_code="uk")
    message = Message(message_id=1, date=NOW, chat=Chat(id=1, type="private"), from_user=actor)

    async def tap(number):
        callback = CallbackQuery(id=str(number), chat_instance="local", from_user=actor,
                                 message=message, data="wt:card:today")
        await dispatcher.feed_update(bot, Update(update_id=number, callback_query=callback))

    await tap(1)
    photos = [call.args[1] for call in transport.await_args_list
              if isinstance(call.args[1], SendPhoto)]
    assert len(photos) == 1 and photos[0].chat_id == 1
    with Image.open(BytesIO(photos[0].photo.data)) as image:
        image.verify()

    def broken(_):
        raise OSError("test font missing")

    monkeypatch.setattr("time_tl.bot.weather_card.render_weather_png", broken)
    await tap(2)
    edits = [call.args[1] for call in transport.await_args_list
             if isinstance(call.args[1], EditMessageText)]
    assert edits and "ПРОГНОЗ ПОГОДИ" in edits[-1].text
    await dispatcher.storage.close()
