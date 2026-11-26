"""Шаблон погодной карточки Time TL. Генерация PNG в памяти."""

from __future__ import annotations

from functools import lru_cache
from io import BytesIO

from PIL import Image, ImageDraw, ImageFont

from .card_graphics import _font, _icon, _lines, draw_brand
from .power_card_text import CARD_MONTHS
from .weather_card_art import backdrop, season, temperature_band, weather_icon, wind_arrow
from .weather_card_model import WeatherCard, condition
from .weather_card_text import TEXT
from .weather_presentation import KYIV

WIDTH, LEFT, RIGHT = 1080, 68, 1012
PALETTE = {
    "ink": "#0F172A", "muted": "#475569", "light": "#EEF2F6", "white": "#FFFFFF",
    "panel": "#F8FAFC", "yellow": "#FFD000", "blue": "#38BDF8", "green": "#16C653",
    "orange": "#F97316", "red": "#EF4444", "navy": "#133957", "line": "#C2D0E1",
}
UV_BANDS = ((3, "uv_low", "#087934"), (6, "uv_mid", "#886400"),
            (8, "uv_high", "#B84206"), (11, "uv_very", "#B91C1C"),
            (float("inf"), "uv_extreme", "#6B21A8"))
HPA_TO_MMHG = .750061683


def temp(value: float | None) -> str:
    if value is None:
        return "—"
    rounded = round(value, 1)
    return f"{rounded:+g}°".replace("-", "−") if rounded else "0°"


def _fit(draw: ImageDraw.ImageDraw, value: str, width: int, preferred: int,
         bold: bool = False) -> ImageFont.FreeTypeFont:
    for size in range(preferred, 15, -1):
        font = _font(size, bold)
        if draw.textlength(value, font=font) <= width:
            return font
    return _font(15, bold)


def _paste_icon(img: Image.Image, name: str, night: bool, xy: tuple[int, int], size: int) -> None:
    layer = weather_icon(name, night).resize((size, size), Image.Resampling.LANCZOS)
    img.paste(layer, xy, layer)


def _weather_panel(img: Image.Image, sky: Image.Image, xy: tuple[int, int], size: tuple[int, int],
                   *, fade_left: bool = False, rounded: bool = False) -> None:
    layer = sky.resize(size, Image.Resampling.BICUBIC)
    if fade_left:
        w, h = size
        fade = Image.new("L", (64, 64))
        fade.putdata([
            round(255 * min(1, x / 32) * min(1, y / 10, (63 - y) / 11, (63 - x) / 10))
            for y in range(64) for x in range(64)
        ])
        mask = fade.resize((w, h), Image.Resampling.BILINEAR)
    elif rounded:
        mask = Image.new("L", size)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] + 15), 22, fill=255)
    else:
        mask = None
    img.paste(layer, xy, mask)


def _metric_icon(draw: ImageDraw.ImageDraw, key: str, x: int, y: int) -> None:
    ink = PALETTE["ink"]
    if key == "humidity":
        draw.arc((x, y + 12, x + 31, y + 42), 5, 175, fill=ink, width=3)
        draw.line((x, y + 26, x + 15, y + 5, x + 30, y + 26), fill=ink, width=3)
    elif key == "wind":
        for dx, dy in ((1, 10), (0, 21), (7, 32)):
            draw.line((x + dx, y + dy, x + 27, y + dy), fill=ink, width=3)
            draw.arc((x + 23, y + dy - 9, x + 37, y + dy + 1), 230, 90, fill=ink, width=2)
    elif key == "uv":
        draw.ellipse((x + 7, y + 9, x + 28, y + 30), outline=ink, width=3)
        draw.line((x + 17, y + 1, x + 17, y + 6), fill=ink, width=3)
        draw.line((x + 17, y + 33, x + 17, y + 39), fill=ink, width=3)
        draw.line((x, y + 19, x + 5, y + 19), fill=ink, width=3)
        draw.line((x + 31, y + 19, x + 37, y + 19), fill=ink, width=3)
    else:
        _icon(draw, "clock", x, y + 7, ink)


@lru_cache(maxsize=16)
def render_weather_png(card: WeatherCard) -> bytes:
    words = TEXT[card.language]
    p = PALETTE
    reading = card.reading
    temp_c = reading.temperature_c if reading else None
    weather_season = season(card.day.month)
    band = temperature_band(temp_c)
    clouds = int((reading.cloud_cover_percent or 0) // 25) if reading else 0
    sky = backdrop(card.period, card.condition, weather_season, band, clouds)
    ruler = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    places = _lines(ruler, card.locality, _font(44, True), 835) or ["—"]
    regions = _lines(ruler, card.region, _font(25), 835) if card.region else []
    extra = 52 * (len(places) - 1) + 30 * len(regions)
    height = 1132 + extra
    image = sky.resize((WIDTH, height), Image.Resampling.BICUBIC)
    shade = Image.new("L", (64, 64))
    shade.putdata([round(230 * min(1, (63 - x) / 38) * min(1, (63 - y) / 15))
                   for y in range(64) for x in range(64)])
    image.paste("#102E53", (0, 0, WIDTH, 145), shade.resize((WIDTH, 145)))
    draw = ImageDraw.Draw(image)
    draw_brand(draw)
    draw.text((176, 85), words["tagline"], font=_font(26), fill=p["white"])
    draw.rounded_rectangle((40, 132, WIDTH - 40, height - 42), 31, fill=p["yellow"])
    draw.rounded_rectangle((40, 120, WIDTH - 40, height - 55), 31, fill=p["panel"])
    hero_bottom = 425 + extra
    _weather_panel(image, sky, (462, 144), (559, hero_bottom - 144), fade_left=True)
    draw = ImageDraw.Draw(image)
    _icon(draw, "pin", LEFT + 5, 148, p["yellow"])
    y = 142
    for name in places:
        draw.text((121, y), name, font=_font(44, True), fill=p["ink"])
        y += 52
    for name in regions:
        draw.text((122, y), name, font=_font(25), fill=p["ink"])
        y += 30
    _icon(draw, "calendar", LEFT + 5, y + 8, p["ink"])
    month = CARD_MONTHS[card.language][card.day.month - 1]
    date_label = f"{words[card.day_label]}, {card.day.day} {month} {card.day.year}"
    draw.text((122, y + 10), date_label, font=_font(24), fill=p["ink"])
    y += 58
    current = temp(temp_c)
    draw.text((LEFT + 10, y), current, font=_fit(draw, current, 276, 115, True), fill=p["ink"])
    _paste_icon(image, card.condition, card.period == "night", (340, y - 7), 166)
    condition_key = "windy" if card.condition == "wind" else card.condition
    condition_text = words[condition_key]
    for line_index, line in enumerate(_lines(draw, condition_text, _font(29, True), 295)):
        draw.text((537, y + 40 + line_index * 37), line, font=_font(29, True), fill=p["ink"],
                  stroke_width=2, stroke_fill="#DDEAF8")
    feels = reading.feels_like_c if reading else None
    feels_label = f"{words['feels']} {temp(feels)}"
    draw.text((LEFT + 12, y + 127), feels_label, font=_font(24), fill=p["ink"])

    y = hero_bottom + 14
    width = (RIGHT - LEFT - 36) // 4
    metrics = reading.metrics if reading else None
    humidity = metrics.humidity if metrics else None
    pressure = metrics.sea_level_pressure_hpa if metrics else None
    pressure_label = "—"
    if pressure is not None:
        pressure_label = f"{pressure * HPA_TO_MMHG:.0f} {words['pressure_unit']}"
    uv = metrics.clear_sky_uv if metrics else None
    wind = reading.wind_speed_ms if reading else None
    entries = (
        ("humidity", "—" if humidity is None else f"{humidity:.0f}%"),
        ("wind", "—" if wind is None else f"{wind:g} {words['speed']}"),
        ("pressure", pressure_label),
        ("uv", "—" if uv is None else f"{uv:g}"),
    )
    for i, (kind, value) in enumerate(entries):
        left = LEFT + i * (width + 12)
        draw.rounded_rectangle((left, y, left + width, y + 79), 20, fill=p["light"])
        _metric_icon(draw, kind, left + 15, y + 20)
        draw.text((left + 58, y + 12), words[kind], font=_font(20), fill=p["ink"])
        color = p["ink"]
        if kind == "uv" and uv is not None:
            _, uv_name, color = next(row for row in UV_BANDS if uv < row[0])
            value = f"{uv:g} · {words[uv_name]}"
            draw.text((left + 58, y + 60), words["uv_sky"], font=_font(14), fill=p["muted"])
        if kind == "pressure" and pressure is not None:
            draw.text((left + 58, y + 60), words["pressure_sea"], font=_font(14), fill=p["muted"])
        length = width - (92 if kind == "wind" else 65)
        draw.text((left + 58, y + 40), value, font=_fit(draw, value, length, 23, True), fill=color)
        if kind == "wind" and metrics and metrics.wind_from_degrees is not None:
            wind_arrow(draw, left + width - 23, y + 53, metrics.wind_from_degrees, p["ink"])

    y += 108
    for i, period in enumerate(card.periods):
        left = LEFT + i * (width + 12)
        low, high = period.low, period.high
        mid = (low + high) / 2 if low is not None and high is not None else None
        period_sky = backdrop(period.name, period.condition, weather_season, temperature_band(mid))
        draw.rounded_rectangle((left, y, left + width, y + 286), 24, fill=p["light"])
        _weather_panel(image, period_sky, (left, y), (width, 154), rounded=True)
        mid_x = left + width // 2
        bright = p["white"] if period.name in {"evening", "night"} else p["ink"]
        border = "#42334F" if period.name in {"evening", "night"} else "#DFEAFA"
        draw.text(
            (mid_x, y + 23), words[period.name], fill=bright, anchor="mm", font=_font(25, True),
            stroke_width=1, stroke_fill=border,
        )
        dt = f"{period.starts % 24:02d}:00–{period.ends % 24:02d}:00"
        draw.text((mid_x, y + 53), dt, fill=bright, anchor="mm", font=_font(19),
                  stroke_width=1, stroke_fill=border)
        _paste_icon(image, period.condition, period.night, (mid_x - 51, y + 62), 102)
        range_label = temp(low) if low == high else f"{temp(low)}…{temp(high)}"
        draw.text((mid_x, y + 182), range_label, font=_fit(draw, range_label, width - 20, 32, True),
                  anchor="mm", fill=p["ink"])
        wind_label = "—" if period.wind is None else f"{period.wind:.1f} {words['speed']}"
        draw.text((mid_x, y + 219), wind_label, font=_font(21), anchor="mm", fill=p["ink"])
        if period.direction is not None:
            wind_arrow(draw, left + width - 40, y + 220, period.direction, p["ink"])
        probability = "—" if period.probability is None else f"{period.probability:g}%"
        draw.text((mid_x, y + 249), f"{probability} · {words['probability']}", font=_font(17),
                  anchor="mm", fill=p["muted"])
        if period.partial:
            draw.text(
                (mid_x, y + 272), words["partial"], font=_font(15), anchor="mm", fill=p["muted"],
            )

    y += 305
    draw.rounded_rectangle((LEFT, y, RIGHT, y + 129), 24, fill=p["light"])
    step = (RIGHT - LEFT) // 6
    for i, hour in enumerate(card.hours):
        x = LEFT + step * i
        if i:
            draw.line((x, y + 15, x, y + 112), fill=p["line"], width=2)
        local = hour.forecast_at.astimezone(KYIV)
        clock_label = f"{local:%H:%M}"
        if local.date() != card.day:
            clock_label += f" · {local:%d.%m}"
        mid_x = x + step // 2
        draw.text((mid_x, y + 19), clock_label, font=_fit(draw, clock_label, step - 17, 21, True),
                  anchor="mm", fill=p["ink"])
        code = hour.weather_code or ""
        _paste_icon(image, condition(hour), code.endswith("_night") or (
            not code.endswith("_day") and (local.hour < 6 or local.hour >= 21)
        ), (mid_x - 34, y + 25), 68)
        draw.text((mid_x, y + 107), temp(hour.temperature_c), font=_font(29, True),
                  anchor="mm", fill=p["ink"])
    if not card.hours:
        draw.text((WIDTH // 2, y + 64), "—", font=_font(28), anchor="mm", fill=p["muted"])
    y += 149
    draw.rounded_rectangle((LEFT, y, RIGHT, y + 62), 20, fill=p["light"])
    _icon(draw, "info", LEFT + 16, y + 15, p["ink"])
    updated = f"{words['updated']}: {card.updated.astimezone(KYIV):%d.%m.%Y, %H:%M}"
    draw.text((LEFT + 62, y + 16), updated, font=_font(26), fill=p["ink"])
    output = BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()
