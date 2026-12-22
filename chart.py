"""Графики недели и месяца картинкой (PNG). Telegram и база здесь не используются."""
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONTS = Path(__file__).parent / "assets" / "fonts"
SCALE = 2                     # рисуем крупнее и уменьшаем — так линии гладкие
WIDTH, HEIGHT = 1200, 760
LEFT, RIGHT, BOTTOM = 110, 50, 120
TOP, TOP_LEGEND = 175, 225    # с легендой («прошлая неделя») сверху нужно больше места

BG = (251, 246, 238)
GRID = (232, 223, 209)
TEXT = (74, 59, 44)
MUTED = (154, 138, 120)
LINE = (192, 122, 58)
PALE = (205, 190, 168)        # прошлая неделя: бледный пунктир
GREEN, YELLOW, RED = (76, 154, 91), (217, 162, 58), (200, 85, 61)
LABEL_H = 28                  # высота подписи «done/planned» с запасом


@dataclass(frozen=True)
class Point:
    label: str        # «Пн» или «1–6»
    date: str         # «14.12»; пусто — второй строки нет
    done: int
    planned: int | None  # None — день ещё не наступил; 0 — дел не было


def color(share: float) -> tuple[int, int, int]:
    return GREEN if share >= 0.7 else YELLOW if share >= 0.4 else RED


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    return ImageFont.truetype(str(FONTS / name), size * SCALE)


def _segments(xs, points, y_of):
    """Куски линии: рвётся там, где дел не было или день ещё впереди."""
    segments, current = [], []
    for x, p in zip(xs, points):
        if p.planned:
            current.append((x, y_of(p.done / p.planned), p))
        elif current:
            segments.append(current)
            current = []
    if current:
        segments.append(current)
    return segments


def _dashed(draw, seg, width, dash, gap) -> None:
    """Пунктир вдоль ломаной: PIL сам его рисовать не умеет."""
    drawing, left = True, dash
    for (x0, y0), (x1, y1) in zip(seg, seg[1:]):
        length = ((x1 - x0) ** 2 + (y1 - y0) ** 2) ** 0.5
        pos = 0.0
        while pos < length:
            step = min(left, length - pos)
            if drawing:
                a, b = pos / length, (pos + step) / length
                draw.line([(x0 + (x1 - x0) * a, y0 + (y1 - y0) * a),
                           (x0 + (x1 - x0) * b, y0 + (y1 - y0) * b)], fill=PALE, width=width)
            pos += step
            left -= step
            if left <= 1e-6:
                drawing = not drawing
                left = dash if drawing else gap


def _y_range(segments, x0, x1):
    """Какие высоты занимает линия на отрезке x0..x1 (None — линии там нет)."""
    ys = []
    for seg in segments:
        for (xa, ya, _), (xb, yb, _) in zip(seg, seg[1:]):
            lo, hi = max(x0, xa), min(x1, xb)
            if lo <= hi:
                for x in (lo, hi):
                    ys.append(ya + (yb - ya) * (x - xa) / (xb - xa))
    return (min(ys), max(ys)) if ys else None


def _render(
    points: list[Point], title: str, subtitle: str,
    previous: list[Point] | None = None, delta: int | None = None,
) -> bytes:
    s = SCALE
    previous = previous if previous and any(p.planned for p in previous) else None
    top = TOP_LEGEND if previous else TOP
    img = Image.new("RGB", (WIDTH * s, HEIGHT * s), BG)
    draw = ImageDraw.Draw(img, "RGBA")
    left, right, top, bottom = LEFT * s, (WIDTH - RIGHT) * s, top * s, (HEIGHT - BOTTOM) * s

    draw.text((50 * s, 40 * s), title, font=_font(40, True), fill=TEXT)
    draw.text((50 * s, 98 * s), subtitle, font=_font(24), fill=MUTED)
    done = sum(p.done for p in points if p.planned)
    planned = sum(p.planned for p in points if p.planned)
    if planned:
        share = done / planned
        draw.text((right, 40 * s), f"{round(100 * share)}%", font=_font(64, True),
                  fill=color(share), anchor="ra")
    if previous and delta is not None:
        text = "как на прошлой" if delta == 0 else \
            f"{'+' if delta > 0 else '−'}{abs(delta)} п.п. к прошлой"
        tint = MUTED if delta == 0 else GREEN if delta > 0 else RED
        draw.text((right, 120 * s), text, font=_font(24, True), fill=tint, anchor="ra")

    def y_of(share: float) -> float:
        return bottom - share * (bottom - top)

    for share in (0, 0.25, 0.5, 0.75, 1):
        y = y_of(share)
        draw.line([(left, y), (right, y)], fill=GRID, width=2 * s)
        draw.text((left - 18 * s, y), f"{round(share * 100)}%", font=_font(20), fill=MUTED, anchor="rm")

    step = (right - left) / len(points)
    xs = [left + step * (i + 0.5) for i in range(len(points))]
    for x, p in zip(xs, points):
        draw.text((x, bottom + 22 * s), p.label, font=_font(26, True), fill=TEXT, anchor="mt")
        if p.date:
            draw.text((x, bottom + 58 * s), p.date, font=_font(20), fill=MUTED, anchor="mt")

    segments = _segments(xs, points, y_of)
    prev_segments = _segments(xs, previous, y_of) if previous else []

    # Прошлая неделя — позади основной линии.
    for seg in prev_segments:
        if len(seg) > 1:
            _dashed(draw, [(x, y) for x, y, _ in seg], 4 * s, 16 * s, 11 * s)
    if previous:
        _legend(draw, 50 * s, 152 * s)

    for seg in segments:
        if len(seg) > 1:
            area = [(seg[0][0], bottom)] + [(x, y) for x, y, _ in seg] + [(seg[-1][0], bottom)]
            draw.polygon(area, fill=(*LINE, 38))
            draw.line([(x, y) for x, y, _ in seg], fill=LINE, width=6 * s, joint="curve")
    r = 11 * s
    half = 52 * s   # половина ширины подписи
    for seg in segments:
        for x, y, p in seg:
            draw.ellipse([x - r, y - r, x + r, y + r], fill=color(p.done / p.planned),
                         outline=(255, 255, 255), width=4 * s)
            # Подпись над точкой; если там проходит линия (пунктир или своя), — под точкой.
            lines = prev_segments + segments
            above = _label_free(lines, x, half, y - r - (10 + LABEL_H) * s, y - r - 10 * s)
            below_fits = y + r + (8 + LABEL_H) * s < bottom - 6 * s
            below = below_fits and _label_free(lines, x, half, y + r + 8 * s,
                                               y + r + (8 + LABEL_H) * s)
            text = f"{p.done}/{p.planned}"
            font = _font(24, True)
            if above or not below:
                draw.text((x, y - r - 10 * s), text, font=font, fill=TEXT, anchor="mb",
                          stroke_width=3 * s, stroke_fill=BG)
            else:
                draw.text((x, y + r + 8 * s), text, font=font, fill=TEXT, anchor="mt",
                          stroke_width=3 * s, stroke_fill=BG)

    img = img.resize((WIDTH, HEIGHT), Image.LANCZOS)
    out = BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()


def _label_free(prev_segments, x, half, y0, y1) -> bool:
    """Не проходит ли линия через рамку подписи."""
    found = _y_range(prev_segments, x - half, x + half)
    return found is None or found[1] < y0 - 4 * SCALE or found[0] > y1 + 4 * SCALE


def _legend(draw, x, y) -> None:
    s = SCALE
    draw.line([(x, y + 13 * s), (x + 36 * s, y + 13 * s)], fill=LINE, width=6 * s)
    draw.text((x + 48 * s, y), "эта неделя", font=_font(22), fill=MUTED)
    x2 = x + 220 * s
    _dashed(draw, [(x2, y + 13 * s), (x2 + 36 * s, y + 13 * s)], 4 * s, 10 * s, 6 * s)
    draw.text((x2 + 48 * s, y), "прошлая", font=_font(22), fill=MUTED)


def render_week(
    points: list[Point], title: str, subtitle: str,
    previous: list[Point] | None = None, delta: int | None = None,
) -> bytes:
    """previous — прошлая неделя тех же дней (по Point на день); delta — разница в п.п."""
    return _render(points, title, subtitle, previous, delta)


def render_month(points: list[Point], title: str, subtitle: str) -> bytes:
    """Одна точка на календарную неделю месяца."""
    return _render(points, title, subtitle)
