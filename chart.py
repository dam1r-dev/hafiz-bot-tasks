"""Недельный график картинкой (PNG). Telegram и база здесь не используются."""
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

FONTS = Path(__file__).parent / "assets" / "fonts"
SCALE = 2                     # рисуем крупнее и уменьшаем — так линии гладкие
WIDTH, HEIGHT = 1200, 720
LEFT, RIGHT, TOP, BOTTOM = 110, 50, 175, 120

BG = (251, 246, 238)
GRID = (232, 223, 209)
TEXT = (74, 59, 44)
MUTED = (154, 138, 120)
LINE = (192, 122, 58)
GREEN, YELLOW, RED = (76, 154, 91), (217, 162, 58), (200, 85, 61)


@dataclass(frozen=True)
class Point:
    label: str        # «Пн»
    date: str         # «14.12»
    done: int
    planned: int | None  # None — день ещё не наступил; 0 — дел не было


def color(share: float) -> tuple[int, int, int]:
    return GREEN if share >= 0.7 else YELLOW if share >= 0.4 else RED


def _font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    name = "DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"
    return ImageFont.truetype(str(FONTS / name), size * SCALE)


def render_week(points: list[Point], title: str, subtitle: str) -> bytes:
    s = SCALE
    img = Image.new("RGB", (WIDTH * s, HEIGHT * s), BG)
    draw = ImageDraw.Draw(img, "RGBA")
    left, right, top, bottom = LEFT * s, (WIDTH - RIGHT) * s, TOP * s, (HEIGHT - BOTTOM) * s

    draw.text((50 * s, 40 * s), title, font=_font(40, True), fill=TEXT)
    draw.text((50 * s, 98 * s), subtitle, font=_font(24), fill=MUTED)
    done = sum(p.done for p in points if p.planned)
    planned = sum(p.planned for p in points if p.planned)
    if planned:
        share = done / planned
        draw.text((right, 40 * s), f"{round(100 * share)}%", font=_font(64, True),
                  fill=color(share), anchor="ra")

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
        draw.text((x, bottom + 58 * s), p.date, font=_font(20), fill=MUTED, anchor="mt")

    # Линия рвётся там, где дел не было или день ещё впереди.
    segments, current = [], []
    for x, p in zip(xs, points):
        if p.planned:
            current.append((x, y_of(p.done / p.planned), p))
        elif current:
            segments.append(current)
            current = []
    if current:
        segments.append(current)

    for seg in segments:
        if len(seg) > 1:
            area = [(seg[0][0], bottom)] + [(x, y) for x, y, _ in seg] + [(seg[-1][0], bottom)]
            draw.polygon(area, fill=(*LINE, 38))
            draw.line([(x, y) for x, y, _ in seg], fill=LINE, width=6 * s, joint="curve")
    r = 11 * s
    for seg in segments:
        for x, y, p in seg:
            draw.ellipse([x - r, y - r, x + r, y + r], fill=color(p.done / p.planned),
                         outline=(255, 255, 255), width=4 * s)
            draw.text((x, y - r - 10 * s), f"{p.done}/{p.planned}", font=_font(24, True),
                      fill=TEXT, anchor="mb")

    img = img.resize((WIDTH, HEIGHT), Image.LANCZOS)
    out = BytesIO()
    img.save(out, "PNG", optimize=True)
    return out.getvalue()
