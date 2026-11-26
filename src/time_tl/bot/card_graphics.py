"""Общие шрифты, перенос текста и фирменные элементы карточек Time TL."""

from __future__ import annotations

from functools import lru_cache

from PIL import ImageDraw, ImageFont


@lru_cache(maxsize=48)
def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    names = ("DejaVuSans-Bold.ttf", "arialbd.ttf") if bold else ("DejaVuSans.ttf", "arial.ttf")
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    raise OSError("No Cyrillic font available for the power card")


def _lines(draw: ImageDraw.ImageDraw, value: str, font: ImageFont.FreeTypeFont,
           width: int) -> list[str]:
    result: list[str] = []
    line = ""
    for word in value.split():
        proposed = f"{line} {word}".strip()
        if draw.textlength(proposed, font=font) <= width:
            line = proposed
            continue
        if line:
            result.append(line)
        line = ""
        for letter in word:
            if line and draw.textlength(line + letter, font=font) > width:
                result.append(line)
                line = ""
            line += letter
    return [*result, line] if line else result


def _icon(draw: ImageDraw.ImageDraw, kind: str, x: int, y: int, fill: str) -> None:
    if kind == "pin":
        draw.polygon([(x + 1, y + 15), (x + 31, y + 15), (x + 16, y + 38)], fill=fill)
        draw.ellipse((x, y, x + 32, y + 32), fill=fill)
        draw.ellipse((x + 9, y + 8, x + 23, y + 22), fill="#0F172A")
    elif kind == "calendar":
        draw.rounded_rectangle((x, y + 5, x + 31, y + 33), radius=5, outline=fill, width=3)
        draw.line([(x + 2, y + 14), (x + 29, y + 14)], fill=fill, width=3)
        for dx in (8, 23):
            draw.line([(x + dx, y), (x + dx, y + 9)], fill=fill, width=3)
    elif kind == "power":
        draw.arc((x, y + 2, x + 30, y + 32), -46, 226, fill=fill, width=3)
        draw.line([(x + 15, y), (x + 15, y + 14)], fill=fill, width=3)
    elif kind == "refresh":
        draw.arc((x, y + 1, x + 30, y + 31), 38, 326, fill=fill, width=3)
        draw.polygon([(x + 23, y + 5), (x + 31, y + 4), (x + 30, y + 14)], fill=fill)
    else:
        draw.ellipse((x, y, x + 31, y + 31), outline=fill, width=3)
        if kind == "clock":
            draw.line([(x + 15, y + 7), (x + 15, y + 16), (x + 23, y + 21)], fill=fill, width=3)
        else:
            draw.ellipse((x + 14, y + 7, x + 17, y + 10), fill=fill)
            draw.line([(x + 15, y + 14), (x + 15, y + 23)], fill=fill, width=3)


def draw_brand(draw: ImageDraw.ImageDraw) -> None:
    draw.arc((60, 25, 146, 111), 15, 340, fill="#FFD000", width=7)
    draw.polygon([(105, 40), (86, 68), (101, 68), (94, 96), (120, 61), (102, 61)],
                 fill="#FFD000")
    draw.text((174, 18), "Time TL", font=_font(51, True), fill="#FFFFFF")
