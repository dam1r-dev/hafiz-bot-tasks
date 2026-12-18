"""Разбор и форматирование дат. Только чистые функции: `now` всегда передаётся явно."""
import re
from datetime import date, datetime, time, timedelta

from config import TZ

DEFAULT_TIME = time(23, 59)

# Месяц определяем по первым трём буквам: «дек», «декабря», «декабрь».
_MONTH_STEMS = {
    "янв": 1, "фев": 2, "мар": 3, "апр": 4, "май": 5, "мая": 5,
    "июн": 6, "июл": 7, "авг": 8, "сен": 9, "окт": 10, "ноя": 11, "дек": 12,
}
_MONTHS_GEN = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
_WEEKDAYS = {
    "понедельник": 0, "пн": 0,
    "вторник": 1, "вт": 1,
    "среда": 2, "среду": 2, "ср": 2,
    "четверг": 3, "чт": 3,
    "пятница": 4, "пятницу": 4, "пт": 4,
    "суббота": 5, "субботу": 5, "сб": 5,
    "воскресенье": 6, "вс": 6,
}
_WEEKDAYS_SHORT = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
_RELATIVE_DAYS = {"сегодня": 0, "завтра": 1, "послезавтра": 2}
_FILLER = {"в", "во", "до", "к"}

_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_NUMERIC_DATE_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})(?:\.(\d{2}|\d{4}))?$")
_YEAR_RE = re.compile(r"^\d{4}$")


def parse_deadline(text: str, now: datetime) -> datetime | None:
    """Распознаёт дедлайн. Возвращает datetime в Asia/Almaty или None — без догадок.

    Форматы: «17.12», «17.12 18:00», «17.12.2027», «17 декабря 18:00»,
    «пятница», «в пятницу 18:00», «завтра», «сегодня 20:00».
    Без времени — 23:59. Без года — ближайшая будущая дата.
    """
    now = now.astimezone(TZ)
    tokens = [t for t in text.lower().replace("ё", "е").split() if t not in _FILLER]
    if not tokens:
        return None

    at = DEFAULT_TIME
    if len(tokens) > 1 and (m := _TIME_RE.match(tokens[-1])):
        hour, minute = int(m[1]), int(m[2])
        if hour > 23 or minute > 59:
            return None
        at = time(hour, minute)
        tokens = tokens[:-1]

    day = _parse_day(tokens, now.date())
    if day is None:
        return None
    day, year_given = day

    result = datetime.combine(day, at, tzinfo=TZ)
    if not year_given and result < now:
        # «10.01» в декабре означает январь следующего года.
        try:
            result = result.replace(year=result.year + 1)
        except ValueError:  # 29.02 в невисокосный год
            return None
    return result


def _parse_day(tokens: list[str], today: date) -> tuple[date, bool] | None:
    """Возвращает (дата, указан_ли_год) или None."""
    try:
        if len(tokens) == 1:
            word = tokens[0]
            if word in _RELATIVE_DAYS:
                return today + timedelta(days=_RELATIVE_DAYS[word]), True
            if word in _WEEKDAYS:
                ahead = (_WEEKDAYS[word] - today.weekday()) % 7 or 7
                return today + timedelta(days=ahead), True
            if m := _NUMERIC_DATE_RE.match(word):
                year = m[3]
                if year is None:
                    return date(today.year, int(m[2]), int(m[1])), False
                y = int(year) + (2000 if len(year) == 2 else 0)
                return date(y, int(m[2]), int(m[1])), True
            return None

        if len(tokens) in (2, 3) and tokens[0].isdigit():
            month = _MONTH_STEMS.get(tokens[1][:3])
            if month is None:
                return None
            if len(tokens) == 3:
                if not _YEAR_RE.match(tokens[2]):
                    return None
                return date(int(tokens[2]), month, int(tokens[0])), True
            return date(today.year, month, int(tokens[0])), False
    except ValueError:  # 31.02 и подобное
        return None
    return None


# ---------- форматирование ----------

def plural(n: int, forms: tuple[str, str, str]) -> str:
    """plural(3, ("день", "дня", "дней")) -> «дня»."""
    n = abs(n)
    if n % 10 == 1 and n % 100 != 11:
        return forms[0]
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return forms[1]
    return forms[2]


def format_dt(dt: datetime, now: datetime | None = None) -> str:
    """«пт, 19 декабря, 23:59» (год добавляется, если не текущий)."""
    dt = dt.astimezone(TZ)
    text = f"{_WEEKDAYS_SHORT[dt.weekday()]}, {dt.day} {_MONTHS_GEN[dt.month - 1]}"
    if now is not None and dt.year != now.astimezone(TZ).year:
        text += f" {dt.year}"
    return f"{text}, {dt:%H:%M}"


def format_remaining(delta: timedelta) -> str:
    """«2 д 5 ч», «3 ч 10 мин», «15 мин», «просрочено»."""
    total_min = int(delta.total_seconds() // 60)
    if total_min < 0:
        return "просрочено"
    days, rest = divmod(total_min, 24 * 60)
    hours, minutes = divmod(rest, 60)
    if days:
        return f"{days} д {hours} ч" if hours else f"{days} д"
    if hours:
        return f"{hours} ч {minutes} мин" if minutes else f"{hours} ч"
    return f"{minutes} мин"
