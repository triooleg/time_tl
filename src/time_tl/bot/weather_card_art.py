"""Локальные слои неба, ландшафта и погодных пиктограмм."""

from __future__ import annotations

import math
import random
from bisect import bisect_right
from functools import lru_cache

from PIL import Image, ImageDraw, ImageFilter

RGB = tuple[int, int, int]
TEMPERATURE_BANDS = (-20, -10, 0, 10, 20, 28, 35)
SKY = {
    "morning": ((69, 121, 187), (255, 191, 119)),
    "day": ((22, 119, 206), (154, 223, 251)),
    "evening": ((46, 51, 113), (255, 155, 79)),
    "night": ((9, 27, 60), (58, 91, 138)),
}
FOLIAGE = {"winter": "#4A6266", "spring": "#4C885F", "summer": "#2D6E50", "autumn": "#A76631"}
RAIN = {"drizzle", "light_rain", "rain", "heavy_rain", "showers", "thunder", "freezing_rain"}
SNOW = {"light_snow", "snow", "heavy_snow", "blizzard"}
STORM = RAIN | SNOW | {"sleet", "hail"}


def temperature_band(temperature: float | None) -> int | None:
    return None if temperature is None else bisect_right(TEMPERATURE_BANDS, temperature)


def season(month: int) -> str:
    return ("winter", "spring", "summer", "autumn")[month % 12 // 3]


def _mix(a: RGB, b: RGB, ratio: float) -> RGB:
    return (round(a[0] + (b[0] - a[0]) * ratio), round(a[1] + (b[1] - a[1]) * ratio),
            round(a[2] + (b[2] - a[2]) * ratio))


@lru_cache(maxsize=40)
def backdrop(
    phase: str, condition: str, part: str, heat: int | None, cloud: int = 0,
) -> Image.Image:
    """Комбинированный фон из небольших переиспользуемых локальных слоёв."""
    w, h = 640, 350
    picture = Image.new("RGB", (w, h))
    draw = ImageDraw.Draw(picture)
    high, low = SKY[phase]
    grey = condition in STORM | {"fog", "mist", "cloudy", "overcast", "unknown"}
    if grey:
        weight = .55 if condition in STORM or condition == "overcast" else .36
        high, low = _mix(high, (70, 86, 110), weight), _mix(low, (187, 194, 205), weight)
    elif cloud:
        high = _mix(high, (102, 125, 165), cloud * .09)
    if heat is not None and heat < 3:
        low = _mix(low, (154, 200, 249), (3 - heat) * .095)
    if heat is not None and heat > 5:
        low = _mix(low, (255, 156, 62), (heat - 5) * .20)
    for y in range(h):
        draw.line((0, y, w, y), fill=_mix(high, low, min(y / (h * .76), 1)))
    rng = random.Random(4242)
    if phase == "night":
        for _ in range(80):
            x, y = rng.randrange(w), rng.randrange(165)
            draw.ellipse((x, y, x + 1, y + 1), fill="#ADCEEE")

    lighting = Image.new("RGBA", picture.size)
    ld = ImageDraw.Draw(lighting)
    if not grey:
        x, y = (465, 135) if phase in {"morning", "evening"} else (505, 66)
        color = (255, 226, 149, 180) if phase != "night" else (203, 223, 255, 100)
        ld.ellipse((x - 70, y - 70, x + 70, y + 70), fill=color)
        lighting = lighting.filter(ImageFilter.GaussianBlur(30))
        picture.paste(lighting, mask=lighting.getchannel("A"))
        disk = Image.new("L", picture.size)
        disk_draw = ImageDraw.Draw(disk)
        disk_draw.ellipse((x - 24, y - 24, x + 24, y + 24), fill=255)
        if phase == "night":
            disk_draw.ellipse((x - 8, y - 31, x + 29, y + 13), fill=0)
        picture.paste("#FFF4CF", (0, 0, w, h), disk)

    if cloud or condition not in {"clear", "unknown"}:
        haze = Image.new("RGBA", picture.size)
        hd = ImageDraw.Draw(haze)
        cloud_color = (209, 223, 246, 155) if not grey else (159, 174, 192, 170)
        for _ in range(14 + 3 * cloud):
            x, y = rng.randrange(-50, w), rng.randrange(24, 189)
            hd.ellipse((x, y, x + rng.randrange(70, 170), y + 18), fill=cloud_color)
        haze = haze.filter(ImageFilter.GaussianBlur(9))
        picture.paste(haze, mask=haze.getchannel("A"))

    draw = ImageDraw.Draw(picture)
    ridge = [(x, 218 + round(16 * math.sin(x / 77))) for x in range(0, w + 1, 8)]
    draw.polygon(ridge + [(w, h), (0, h)], fill=FOLIAGE[part])
    water: RGB = (35, 78, 119) if phase == "night" else _mix(high, low, .45)
    for y in range(237, h):
        draw.line((0, y, w, y), fill=_mix(water, (22, 58, 89), (y - 237) / 160))
    for _ in range(100):
        y, x = rng.randrange(241, h), rng.randrange(w)
        draw.line((x, y, min(w, x + rng.randrange(6, 29)), y), fill=_mix(water, low, .30))
    for x in range(378, w, 13):
        roof = rng.randrange(192, 226)
        draw.rectangle((x, roof, x + rng.randrange(5, 11), 237), fill="#384E6B")
    if condition in {"fog", "mist"}:
        fog = Image.new("RGBA", picture.size, (222, 229, 237, 83))
        picture.paste(fog, mask=fog.getchannel("A"))
    if condition in STORM:
        for _ in range(95 if condition.startswith("heavy") else 48):
            x, y = rng.randrange(w), rng.randrange(h)
            if condition in SNOW | {"sleet", "hail"}:
                draw.ellipse((x, y, x + 2, y + 2), fill="#DFECFA")
            else:
                draw.line((x, y, x - 4, y + 12), fill="#ACC9DD", width=1)
    return picture


@lru_cache(maxsize=56)
def weather_icon(condition: str, night: bool) -> Image.Image:
    size = 156
    image = Image.new("RGBA", (size, size))
    draw = ImageDraw.Draw(image)
    clear = condition in {"clear", "fair", "partly"}
    if clear:
        x, y = (68, 60) if condition == "clear" else (61, 53)
        if night:
            moon = Image.new("RGBA", image.size)
            moon_draw = ImageDraw.Draw(moon)
            moon_draw.ellipse((x - 38, y - 38, x + 38, y + 38), fill="#E5EFFF")
            moon_draw.ellipse((x - 17, y - 51, x + 52, y + 15), fill=(0, 0, 0, 0))
            image.alpha_composite(moon)
        else:
            for index in range(8):
                angle = index * math.pi / 4
                a = (x + 42 * math.cos(angle), y + 42 * math.sin(angle))
                b = (x + 51 * math.cos(angle), y + 51 * math.sin(angle))
                draw.line((a, b), fill="#FFCC20", width=6)
            for radius in range(35, 0, -1):
                shade = _mix((254, 160, 12), (255, 237, 100), 1 - radius / 36)
                draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=shade)
    if condition not in {"clear", "unknown", "wind"}:
        mask = Image.new("L", image.size)
        md = ImageDraw.Draw(mask)
        md.rounded_rectangle((28, 66, 145, 113), radius=23, fill=255)
        md.ellipse((56, 39, 120, 106), fill=255)
        md.ellipse((31, 56, 89, 108), fill=255)
        cloud = Image.new("RGBA", image.size)
        cd = ImageDraw.Draw(cloud)
        lower = (76, 125, 184) if night or condition in STORM else (141, 188, 229)
        for y in range(size):
            shade = _mix((249, 252, 255), lower, max(0, min(1, (y - 48) / 68)))
            cd.line((0, y, size, y), fill=shade)
        cloud.putalpha(mask)
        image.alpha_composite(cloud)
    if condition in RAIN | {"sleet", "hail"}:
        for x in (48, 72, 97, 121):
            if condition in {"hail", "freezing_rain"}:
                draw.ellipse((x, 118, x + 8, 126), fill="#97C6FA")
            else:
                draw.line((x, 120, x - 8, 138), fill="#44A6E7", width=5)
    if condition in SNOW | {"sleet"}:
        for x in (49, 81, 114):
            for angle in (0, math.pi / 3, 2 * math.pi / 3):
                dx, dy = 6 * math.cos(angle), 6 * math.sin(angle)
                draw.line((x - dx, 132 - dy, x + dx, 132 + dy), fill="#94CBF8", width=3)
    if condition == "thunder":
        draw.polygon([(90, 108), (72, 129), (85, 129), (77, 151), (106, 120), (92, 120)],
                     fill="#FFCD22")
    if condition in {"fog", "mist", "wind"}:
        for x, y in ((26, 112), (37, 123), (20, 134)):
            draw.rounded_rectangle((x, y, x + 108, y + 4), radius=2, fill="#ABC9E5")
    if condition == "unknown":
        draw.arc((38, 41, 117, 120), 4, 358, fill="#9DB3C8", width=6)
        draw.line((57, 82, 98, 82), fill="#9DB3C8", width=6)
    return image


def wind_arrow(draw: ImageDraw.ImageDraw, x: int, y: int, degrees: float, color: str) -> None:
    angle = math.radians(degrees)
    vx, vy = -math.sin(angle), math.cos(angle)
    tip = (x + 10 * vx, y + 10 * vy)
    draw.line(((x - 9 * vx, y - 9 * vy), tip), fill=color, width=3)
    for side in (-1, 1):
        draw.line((tip, (tip[0] - 7 * vx + side * 5 * vy, tip[1] - 7 * vy - side * 5 * vx)),
                  fill=color, width=3)
