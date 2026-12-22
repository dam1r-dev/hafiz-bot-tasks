"""Закат в Алматы без внешних сервисов: формулы NOAA. Telegram и база здесь не используются."""
import math
from datetime import date, datetime, timedelta, timezone

from config import TZ

LAT, LON = 43.2389, 76.8897   # Алматы; долгота восточная
ZENITH = 90.833               # центр солнца у горизонта с учётом рефракции


def _solar(jd: float) -> tuple[float, float]:
    """(уравнение времени в минутах, склонение солнца в радианах) на момент jd."""
    t = (jd - 2451545.0) / 36525.0
    l0 = math.radians((280.46646 + t * (36000.76983 + t * 0.0003032)) % 360)
    m = math.radians(357.52911 + t * (35999.05029 - 0.0001537 * t))
    e = 0.016708634 - t * (0.000042037 + 0.0000001267 * t)
    c = (math.sin(m) * (1.914602 - t * (0.004817 + 0.000014 * t))
         + math.sin(2 * m) * (0.019993 - 0.000101 * t) + math.sin(3 * m) * 0.000289)
    omega = math.radians(125.04 - 1934.136 * t)
    lam = math.radians(math.degrees(l0 + math.radians(c)) - 0.00569 - 0.00478 * math.sin(omega))
    eps0 = 23 + (26 + (21.448 - t * (46.815 + t * (0.00059 - t * 0.001813))) / 60) / 60
    eps = math.radians(eps0 + 0.00256 * math.cos(omega))
    y = math.tan(eps / 2) ** 2
    eqtime = 4 * math.degrees(
        y * math.sin(2 * l0) - 2 * e * math.sin(m) + 4 * e * y * math.sin(m) * math.cos(2 * l0)
        - 0.5 * y * y * math.sin(4 * l0) - 1.25 * e * e * math.sin(2 * m)
    )
    return eqtime, math.asin(math.sin(eps) * math.sin(lam))


def _sunset_minutes(jd_midnight: float, guess: float) -> float:
    """Минуты от полуночи UTC до заката; guess — прикидка момента для расчёта солнца."""
    eqtime, decl = _solar(jd_midnight + guess / 1440)
    lat = math.radians(LAT)
    cos_ha = math.cos(math.radians(ZENITH)) / (math.cos(lat) * math.cos(decl)) - math.tan(lat) * math.tan(decl)
    ha = math.degrees(math.acos(max(-1.0, min(1.0, cos_ha))))
    return 720 - 4 * LON - eqtime + 4 * ha


def sunset(day: date) -> datetime:
    """Время заката в Алматы в часовом поясе TZ (с точностью до минуты-двух)."""
    jd = day.toordinal() + 1721424.5          # юлианская дата полуночи UTC этого дня
    minutes = 720 - 4 * LON
    for _ in range(2):                        # уточняем: положение солнца к закату другое
        minutes = _sunset_minutes(jd, minutes)
    midnight = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    return (midnight + timedelta(minutes=minutes)).astimezone(TZ)
