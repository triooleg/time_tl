"""Draw a shareable outage schedule entirely in memory."""

from __future__ import annotations

from io import BytesIO

from PIL import Image, ImageDraw, ImageFont


def _font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont:
    names = ("DejaVuSans-Bold.ttf", "arialbd.ttf") if bold else ("DejaVuSans.ttf", "arial.ttf")
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    raise OSError("No Cyrillic font available for the power card")


def render_power_png(
    *, provider: str, group: str, day: str, updated: str, intervals: tuple[tuple[str, str], ...],
    reference_only: bool, incomplete: bool, source: str | None,
) -> bytes:
    width, margin = 840, 48
    rows = max(1, (len(intervals) + 1) // 2)
    footer = 316 + rows * 90
    image = Image.new("RGB", (width, footer + 140), "#F2F5FA")
    draw = ImageDraw.Draw(image)
    text = "#12253E"
    muted = "#48627B"
    draw.rounded_rectangle((20, 20, width - 20, footer + 120), radius=28, fill="#FFFFFF")
    draw.rounded_rectangle((20, 20, width - 20, 200), radius=28, fill="#12253E")
    draw.text((margin, 43), "TIME TL  /  ЕЛЕКТРОЕНЕРГІЯ", font=_font(21, bold=True), fill="#B8D6FC")
    draw.text((margin, 83), "Графік відключень", font=_font(50, bold=True), fill="#FFFFFF")
    draw.text((margin, 155), f"{day}  ·  за київським часом", font=_font(25), fill="#E4EEFF")

    draw.text((margin, 221), provider, font=_font(26, bold=True), fill=text)
    draw.rounded_rectangle((margin, 265, 225, 306), radius=12, fill="#E1EDFD")
    draw.text((margin + 14, 271), f"Черга {group}", font=_font(22, bold=True), fill=text)
    box_width = (width - margin * 2 - 14) // 2
    times, compact_times, labels = _font(28, bold=True), _font(18, bold=True), _font(19)
    for index, (period, label) in enumerate(intervals):
        x = margin + (index % 2) * (box_width + 14)
        y = 320 + (index // 2) * 90
        background = "#E1EDFD" if label == "За графіком" else "#FFF0D5"
        draw.rounded_rectangle((x, y, x + box_width, y + 76), radius=14, fill=background)
        fits = draw.textlength(period, font=times) <= box_width - 30
        time_font = times if fits else compact_times
        draw.text((x + 15, y + 8), period, font=time_font, fill=text)
        draw.text((x + 15, y + 45), label, font=labels, fill=muted)
    if not intervals:
        draw.text((margin, 338), "Планових відключень немає", font=times, fill=text)

    detail = _font(19)
    if reference_only:
        note = "Додаткові обмеження можуть змінити час відключень."
    elif incomplete:
        note = "Частину графіка ще не підтверджено."
    else:
        note = "Час може змінюватися. Можливі відключення поза графіком."
    draw.text((margin, footer + 8), note, font=detail, fill=text)
    draw.text((margin, footer + 40), f"Дані перевірено: {updated}", font=detail, fill=muted)
    if source:
        draw.text((margin, footer + 72), source, font=detail, fill=muted)
    stream = BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()
