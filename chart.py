"""Графики недели, месяца и расписание дня картинкой (PNG). Telegram и база не используются."""
from dataclasses import dataclass
from datetime import date, datetime, time
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

import parsing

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


# ---------- расписание дня ----------

DAY_W = 900
AXIS_L, AXIS_R = 100, 20      # слева подписи часов
HOUR_H = 88
SLOT_MIN = 30                 # высота блока — полчаса
BLOCK_H = HOUR_H * SLOT_MIN // 60
MAX_COLUMNS = 3               # уже — названия не читаются; лишнее сдвигается ниже
BLUE = (66, 118, 184)
# статус -> (заливка, рамка, толщина рамки, цвет текста)
STYLES = {
    "done": ((217, 237, 220), GREEN, 2, TEXT),
    "missed": ((246, 219, 212), RED, 2, TEXT),
    "skipped": ((228, 226, 222), (176, 170, 160), 2, MUTED),
    "open": ((242, 234, 221), (214, 201, 180), 2, TEXT),
    "late": ((242, 234, 221), YELLOW, 4, TEXT),
    "task": ((220, 232, 247), BLUE, 2, TEXT),
    "task_done": ((217, 237, 220), GREEN, 2, TEXT),
}


@dataclass(frozen=True)
class DayItem:
    kind: str            # habit, task, tail, iftar
    at: time | None
    title: str
    status: str = "open"  # done, missed, skipped, open, late (habit); open, done (task)
    extra: str = ""       # счётчик «33/100»


@dataclass(frozen=True)
class Placed:
    item: DayItem
    top: int             # минуты от полуночи (не раньше времени дела)
    column: int
    columns: int


def layout_day(items: list[DayItem]) -> list[Placed]:
    """Пересекающиеся по времени дела — в соседние колонки, блоки не налезают друг на друга."""
    placed, cluster, ends = [], [], []

    def close() -> None:
        placed.extend(Placed(item, top, column, len(ends)) for item, top, column in cluster)
        cluster.clear()
        ends.clear()

    for item in sorted((i for i in items if i.at is not None and i.kind in ("habit", "task")),
                       key=lambda i: (i.at, i.kind, i.title)):
        top = item.at.hour * 60 + item.at.minute
        if ends and top >= max(ends):
            close()
        column = next((n for n, end in enumerate(ends) if end <= top), None)
        if column is None and len(ends) < MAX_COLUMNS:
            column = len(ends)
            ends.append(0)
        elif column is None:
            column = ends.index(min(ends))
            top = ends[column]
        ends[column] = top + SLOT_MIN
        cluster.append((item, top, column))
    close()
    return placed


def _plain(text: str) -> str:
    """Без эмодзи: в DejaVu цветных значков нет, вместо них были бы квадраты."""
    return " ".join("".join(c for c in text if ord(c) < 0x1F000 and c not in "\ufe0f\u200d").split())


def _fit(draw, text: str, font, width: float) -> str:
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text.rstrip() + "…" if text else ""


def render_day(items: list[DayItem], now: datetime) -> bytes:
    """Вертикальная шкала дня: дела и задачи по времени, «Хвосты» сверху, красная черта — сейчас."""
    s = SCALE
    placed = layout_day(items)
    tails = [i for i in items if i.kind == "tail"]
    iftar = next((i for i in items if i.kind == "iftar"), None)
    day: date = now.date()

    tops = [p.top for p in placed]
    first = min([7 * 60, *tops]) // 60
    last = max([23 * 60, *(t + SLOT_MIN for t in tops)])
    last = -(-last // 60)  # вверх до часа

    header = 90
    tails_h = 50 + 32 * min(len(tails), 3) + 16 if tails else 0
    axis_top = header + tails_h + 24
    height = axis_top + (last - first) * HOUR_H + 24 + 56  # снизу легенда

    img = Image.new("RGB", (DAY_W * s, height * s), BG)
    draw = ImageDraw.Draw(img)
    title_font, text_font, small = _font(36, True), _font(23), _font(20)
    bold = _font(20, True)

    def box(x0, y0, x1, y1, fill, outline=None, width=0, radius=10):
        draw.rounded_rectangle([x0 * s, y0 * s, x1 * s, y1 * s], radius=radius * s,
                               fill=fill, outline=outline, width=width * s)

    def put(x, y, text, font, fill=TEXT, anchor="la"):
        draw.text((x * s, y * s), text, font=font, fill=fill, anchor=anchor)

    put(24, 28, parsing.format_day(day), title_font)
    if iftar:
        put(DAY_W - 24, 42, f"ифтар ≈{iftar.at:%H:%M}", bold, GREEN, "ra")

    if tails:
        box(20, header, DAY_W - 20, header + tails_h - 4, (250, 232, 225), RED, 2)
        put(40, header + 14, f"Хвосты: {len(tails)}", _font(24, True), RED)
        for n, item in enumerate(tails[:3]):
            line = _fit(draw, f"• {_plain(item.title)}", text_font, (DAY_W - 90) * s)
            put(40, header + 50 + 32 * n, line, text_font)

    def y_of(minutes: float) -> float:
        return axis_top + (minutes - first * 60) * HOUR_H / 60

    minute = now.hour * 60 + now.minute
    show_now = first * 60 <= minute <= last * 60
    for hour in range(first, last + 1):
        y = y_of(hour * 60)
        draw.line([(AXIS_L * s, y * s), ((DAY_W - AXIS_R) * s, y * s)], fill=GRID, width=2 * s)
        if not (show_now and abs(hour * 60 - minute) < 30):  # не под подписью «сейчас»
            put(AXIS_L - 14, y, f"{hour:02}:00", small, MUTED, "rm")
    if show_now:
        y = y_of(minute)  # черта под блоками: текст она не перечёркивает
        draw.line([((AXIS_L - 8) * s, y * s), ((DAY_W - 2) * s, y * s)], fill=RED, width=3 * s)
        put(AXIS_L - 14, y - 2, "сейчас", _font(18, True), RED, "rd")
        put(AXIS_L - 14, y + 2, f"{now:%H:%M}", bold, RED, "ra")

    area = DAY_W - AXIS_R - AXIS_L - 8
    for p in placed:
        item = p.item
        width = area / p.columns
        x0 = AXIS_L + 8 + p.column * width
        x1 = x0 + width - 6
        y0 = y_of(p.top) + 1
        y1 = y0 + BLOCK_H - 3
        key = item.status if item.kind == "habit" else "task_done" if item.status == "done" else "task"
        fill, outline, border, ink = STYLES[key]
        box(x0, y0, x1, y1, fill, outline, border)
        middle = (y0 + y1) / 2
        left = x0 + 10
        if item.kind == "task":  # флажок
            pole = x0 + 12
            draw.line([(pole * s, (y0 + 8) * s), (pole * s, (y1 - 7) * s)], fill=outline, width=3 * s)
            draw.polygon([(pole * s, (y0 + 8) * s), ((pole + 16) * s, (y0 + 15) * s),
                          (pole * s, (y0 + 22) * s)], fill=outline)
            left = x0 + 36
        right = x1 - 10
        if item.extra:
            put(right, middle, item.extra, bold, ink, "rm")
            right -= draw.textlength(item.extra, font=bold) / s + 8
        label = _fit(draw, f"{item.at:%H:%M} {_plain(item.title)}", text_font, (right - left) * s)
        put(left, middle, label, text_font, ink, "lm")

    x, y = 24, height - 34
    for key, name in (("done", "сделано"), ("missed", "не сделано"), ("skipped", "пропуск"),
                      ("late", "не отмечено"), ("open", "впереди"), ("task", "задача")):
        fill, outline, border, _ = STYLES[key]
        box(x, y - 10, x + 22, y + 10, fill, outline, border, radius=5)
        put(x + 30, y, name, small, MUTED, "lm")
        x += 30 + draw.textlength(name, font=small) / s + 14

    img = img.resize((DAY_W, height), Image.LANCZOS)
    out = BytesIO()
    img.save(out, "PNG")
    return out.getvalue()
