"""Локальный шаблон Time TL. PNG записывается только в память."""

from __future__ import annotations

from functools import lru_cache
from io import BytesIO

from PIL import Image, ImageDraw

from time_tl.domain.power_outages.models import PowerState, aware
from time_tl.domain.power_outages.normalization import KYIV

from .card_graphics import _font, _icon, _lines, draw_brand
from .power_card_model import CardData
from .power_card_text import CARD_MONTHS, TEXT, duration_label

COLORS = {
    "navy": "#0F172A", "blue": "#18334F", "accent": "#FFD000", "tiles": "#FFF1A6",
    "power": "#16C653", "outage": "#FFD000", "unknown": "#94A3B8", "panel": "#F8FAFC",
    "subpanel": "#EEF2F6", "muted": "#475569", "white": "#FFFFFF", "line": "#D6DEE8",
}
WIDTH, EDGE, INSET, RIGHT = 1080, 36, 72, 1008


def _tower(draw: ImageDraw.ImageDraw, x: int, y: int, h: int) -> None:
    ink = "#101B2C"
    half = h // 4
    draw.line([(x - half, y), (x, y - h), (x + half, y)], fill=ink, width=3)
    for frac in (0.78, 0.57, 0.35):
        at = y - int(h * frac)
        spread = int(half * (1.5 - frac))
        collar = int(half * (1 - frac))
        draw.line([(x - spread, at + 7), (x, at - 10), (x + spread, at + 7)], fill=ink, width=2)
        draw.line([(x - collar, at), (x + collar, at + h // 6)], fill=ink, width=2)
        draw.line([(x + collar, at), (x - collar, at + h // 6)], fill=ink, width=2)


@lru_cache(maxsize=1)
def _brand_background() -> Image.Image:
    """Тёмно-синий фон, закат и эмблема вычисляются один раз на процесс."""
    ysize = 185
    background = Image.new("RGB", (WIDTH, ysize), COLORS["navy"])
    pixels = []
    for y in range(ysize):
        for x in range(WIDTH):
            glow = max(0.0, 1 - ((x - 932) / 450) ** 2 - ((y - 162) / 126) ** 2) ** 2
            cyan = x / WIDTH
            pixels.append((int(12 + 190 * glow), int(25 + 70 * glow + 20 * cyan),
                           int(44 + 35 * cyan - 21 * glow)))
    background.putdata(pixels)
    draw = ImageDraw.Draw(background)
    for x, y, h in ((775, 168, 75), (921, 185, 173), (1034, 178, 81)):
        _tower(draw, x, y, h)
    for shift in (0, 12, 24):
        draw.line([(751, 141 + shift), (884, 82 + shift), (1079, 4 + shift)], fill="#172233")
    draw_brand(draw)
    return background


def render_power_png(card: CardData) -> bytes:
    from .power_service import _time_range

    words = TEXT[card.language]
    c = COLORS
    title, regular, small = _font(35, True), _font(26), _font(20)
    ruler = ImageDraw.Draw(Image.new("RGB", (1, 1)))
    region_lines = _lines(ruler, card.region or card.provider, _font(42, True), RIGHT - 138)
    provider_lines = _lines(ruler, card.provider, regular, RIGHT - 138) if card.region else []
    label = words[card.status]
    footer_text = [words["midnight"], words["footer"]]
    if card.status == "reference":
        footer_text.insert(0, words["restricted"])
    if card.dst:
        footer_text.insert(0, words["dst"])
    footer_lines = [
        line for item in footer_text for line in _lines(ruler, item, small, RIGHT - 128)
    ]
    cols = min(3, max(1, len(card.intervals)))
    interval_rows = max(1, (len(card.intervals) + cols - 1) // cols)
    interval_height = interval_rows * 97 if card.intervals else 9
    height = 814 + 50 * len(region_lines) + 33 * len(provider_lines) + interval_height
    height += 30 * len(footer_lines)
    extra_spacing = max(0, (1084 - height + 2) // 3)
    height += extra_spacing * 3
    image = Image.new("RGB", (WIDTH, height), c["blue"])
    image.paste(_brand_background(), (0, 0))
    draw = ImageDraw.Draw(image)
    draw.text((176, 85), words["tagline"], font=regular, fill=c["white"])
    draw.rounded_rectangle((EDGE, 145, WIDTH - EDGE, height - EDGE), radius=32, fill=c["accent"])
    panel_bounds = (EDGE, 138, WIDTH - EDGE, height - EDGE - 11)
    draw.rounded_rectangle(panel_bounds, radius=32, fill=c["panel"])
    y = 168
    _icon(draw, "pin", INSET, y + 6, c["accent"])
    for line in region_lines:
        draw.text((124, y), line, font=_font(42, True), fill=c["navy"])
        y += 50
    for line in provider_lines:
        draw.text((124, y), line, font=regular, fill=c["navy"])
        y += 33
    y += 13
    queue = f"{words['group']} {card.group}"
    draw.rounded_rectangle((INSET, y, INSET + 253, y + 61), radius=30, fill=c["accent"])
    draw.text((INSET + 25, y + 7), queue, font=_font(38, True), fill=c["navy"])
    y += 83
    _icon(draw, "calendar", INSET, y, c["navy"])
    month = CARD_MONTHS[card.language][card.day.month - 1]
    date_label = f"{card.day.day} {month} {card.day.year} · {words['zone']}"
    draw.text((124, y), date_label, font=regular, fill=c["navy"])
    y += 62
    draw.text((INSET, y), label, font=title, fill=c["navy"])
    y += 53
    width = (RIGHT - INSET - (cols - 1) * 16) // cols
    for i, interval in enumerate(card.intervals):
        x, top = INSET + (i % cols) * (width + 16), y + (i // cols) * 97
        draw.rounded_rectangle((x, top, x + width, top + 80), radius=18, fill=c["tiles"])
        _icon(draw, "power", x + 12, top + 20, c["navy"])
        period = _time_range(interval, card.day)
        font = _font(28, True)
        if draw.textlength(period, font=font) > width - 58:
            font = _font(16, True)
        draw.text((x + 54, top + 10), period, font=font, fill=c["navy"])
        seconds = int((aware(interval.ends_at) - aware(interval.starts_at)).total_seconds())
        label = duration_label(seconds, card.language)
        if interval.state is PowerState.POSSIBLE_OUTAGE and card.status != "reference":
            label += f" · {words['possible']}"
        draw.text((x + 54, top + 45), label, font=small, fill=c["muted"])
    y += interval_height + extra_spacing

    total = "—" if card.total_seconds is None else duration_label(card.total_seconds, card.language)
    updated = card.updated.astimezone(KYIV).strftime("%d.%m.%Y, %H:%M") if card.updated else "—"
    created = card.created.astimezone(KYIV).strftime("%d.%m.%Y, %H:%M")
    info_width = (RIGHT - INSET - 32) // 3
    for i, (icon, key, value) in enumerate((
        ("clock", "total", total),
        ("calendar", "updated", updated),
        ("refresh", "created", created),
    )):
        x = INSET + i * (info_width + 16)
        draw.rounded_rectangle((x, y, x + info_width, y + 103), radius=18, fill=c["subpanel"])
        _icon(draw, icon, x + 15, y + 31, c["navy"])
        draw.text((x + 58, y + 18), words[key], font=small, fill=c["muted"])
        draw.text((x + 58, y + 55), value, font=_font(23, True), fill=c["navy"])
    y += 132 + extra_spacing
    draw.text((INSET, y), words["timeline"], font=title, fill=c["navy"])
    y += 60
    step = (RIGHT - INSET) / 48
    for i, slot in enumerate(card.slots):
        left, right = round(INSET + i * step), round(INSET + (i + 1) * step) - 3
        draw.rounded_rectangle((left, y, right, y + 38), radius=4, fill=c[slot[0][0]])
        if len(slot) > 1:
            offset = 0.0
            for color, portion in slot:
                x0 = left + round((right - left + 1) * offset)
                offset += portion
                x1 = min(right, left + round((right - left + 1) * offset) - 1)
                if x1 >= x0:
                    draw.rectangle((x0, y + 3, x1, y + 35), fill=c[color])
    for hour in range(0, 25, 3):
        x = round(INSET + hour * 2 * step)
        draw.line([(x, y + 42), (x, y + 51)], fill=c["muted"])
        draw.text((x, y + 60), f"{hour:02d}:00", anchor="mm", font=small, fill=c["navy"])
    y += 91
    x = INSET
    for key in ("power", "outage", "unknown"):
        if key == "unknown" and not any(state == key for slot in card.slots for state, _ in slot):
            continue
        draw.rounded_rectangle((x, y, x + 22, y + 22), radius=5, fill=c[key])
        draw.text((x + 33, y - 2), words[key], font=small, fill=c["navy"])
        x += 65 + int(draw.textlength(words[key], font=small))
    y += 58 + extra_spacing
    draw.line([(INSET, y), (RIGHT, y)], fill=c["line"], width=2)
    y += 22
    _icon(draw, "info", INSET, y, c["navy"])
    for line in footer_lines:
        draw.text((124, y), line, font=small, fill=c["navy"])
        y += 30

    stream = BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()
