"""Разбор и форматирование дат. Только чистые функции: `now` всегда передаётся явно."""
import re
from datetime import date, datetime, time, timedelta

from config import TZ

DEFAULT_TIME = time(23, 59)

_MONTHS_GEN = (
    "января", "февраля", "марта", "апреля", "мая", "июня",
    "июля", "августа", "сентября", "октября", "ноября", "декабря",
)
_MONTHS_NOM = (
    "январь", "февраль", "март", "апрель", "май", "июнь",
    "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь",
)
# Только точные формы: «5 марок» в названии задачи — это не 5 марта.
_MONTHS = {
    form: number
    for number, (gen, nom) in enumerate(zip(_MONTHS_GEN, _MONTHS_NOM), start=1)
    for form in (gen, nom, gen[:3])
} | {"сент": 9, "нояб": 11}
_WEEKDAYS = {
    form: number
    for number, forms in enumerate((
        "понедельник понедельника понедельнику пн",
        "вторник вторника вторнику вт",
        "среда среду среды среде ср",
        "четверг четверга четвергу чт",
        "пятница пятницу пятницы пятнице пт",
        "суббота субботу субботы субботе сб",
        "воскресенье воскресенья воскресенью вс",
    ))
    for form in forms.split()
}
_WEEKDAYS_SHORT = ("пн", "вт", "ср", "чт", "пт", "сб", "вс")
_RELATIVE_DAYS = {"сегодня": 0, "завтра": 1, "послезавтра": 2}
_FILLER = {"в", "во", "до", "к", "на"}
_MAX_DATE_TOKENS = 6  # «до 17 декабря 2027 в 18:00»

_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})$")
_NUMERIC_DATE_RE = re.compile(r"^(\d{1,2})\.(\d{1,2})(?:\.(\d{2}|\d{4}))?$")
_YEAR_RE = re.compile(r"^\d{4}$")


def parse_deadline(text: str, now: datetime) -> datetime | None:
    """Распознаёт дедлайн. Возвращает datetime в Asia/Almaty или None — без догадок.

    Время может стоять до или после дня. Форматы: «17.12», «17.12 18:00», «17.12.2027», «17 декабря 18:00»,
    «пятница», «в пятницу 18:00», «завтра», «сегодня 20:00».
    Без времени — 23:59. Без года — ближайшая будущая дата.
    """
    now = now.astimezone(TZ)
    words = (w.strip(",;") for w in text.lower().replace("ё", "е").split())
    tokens = [w for w in words if w and w not in _FILLER]
    if not tokens:
        return None

    at = DEFAULT_TIME
    if len(tokens) > 1 and _TIME_RE.match(tokens[0]):
        tokens = tokens[1:] + tokens[:1]  # «18:00 завтра» → «завтра 18:00»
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
            month = _MONTHS.get(tokens[1])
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


def split_task(text: str, now: datetime) -> tuple[str, datetime | None]:
    """Делит «Сдать отчёт завтра 17:00» на название и дедлайн.

    Дата ищется в конце текста, затем в начале («завтра сдать отчёт в 17:00»).
    Если даты нет — (весь текст, None). Если кроме даты ничего нет — ("", дата).
    """
    tokens = text.split()
    if (whole := parse_deadline(text, now)) is not None:
        return "", whole

    sizes = range(min(_MAX_DATE_TOKENS, len(tokens) - 1), 0, -1)
    for n in sizes:
        if (dt := parse_deadline(" ".join(tokens[-n:]), now)) is not None:
            return _clean_title(tokens[:-n]), dt

    for n in sizes:
        if parse_deadline(" ".join(tokens[:n]), now) is None:
            continue
        rest = tokens[n:]
        if len(rest) > 1 and _TIME_RE.match(rest[-1]):
            with_time = parse_deadline(" ".join([*tokens[:n], rest[-1]]), now)
            if with_time is not None:
                rest = rest[:-1]
                if len(rest) > 1 and rest[-1].lower() in _FILLER:
                    rest = rest[:-1]
                return _clean_title(rest), with_time
        return _clean_title(rest), parse_deadline(" ".join(tokens[:n]), now)
    return " ".join(tokens), None


def _clean_title(tokens: list[str]) -> str:
    return " ".join(tokens).strip(" ,;:—–-")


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


def format_when(dt: datetime, now: datetime) -> str:
    """Как format_dt, но ближайшие дни словами: «сегодня, 18:00», «завтра, 10:00»."""
    dt, now = dt.astimezone(TZ), now.astimezone(TZ)
    word = {-1: "вчера", 0: "сегодня", 1: "завтра"}.get((dt.date() - now.date()).days)
    return f"{word}, {dt:%H:%M}" if word else format_dt(dt, now)


def format_in(delta: timedelta) -> str:
    """Срок для фразы «через …»: «3 часа», «5 часов 20 минут», «40 минут»."""
    total_min = max(1, round(delta.total_seconds() / 60))
    hours, minutes = divmod(total_min, 60)
    parts = []
    if hours:
        parts.append(f"{hours} {plural(hours, ('час', 'часа', 'часов'))}")
    if minutes:
        parts.append(f"{minutes} {plural(minutes, ('минуту', 'минуты', 'минут'))}")
    return " ".join(parts)


def urgency(deadline: datetime | None, now: datetime) -> str:
    """Цветная метка срочности."""
    if deadline is None:
        return "⚪️"
    left = deadline - now
    if left <= timedelta(0):
        return "‼️"
    if left < timedelta(days=1):
        return "🔴"
    return "🟡" if left <= timedelta(days=3) else "🟢"


def shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
