"""Разбор и форматирование дат. Только чистые функции: `now` всегда передаётся явно."""
import calendar
import re
from dataclasses import dataclass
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
_MONTHS_DAT = (
    "январю", "февралю", "марту", "апрелю", "маю", "июню",
    "июлю", "августу", "сентябрю", "октябрю", "ноябрю", "декабрю",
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
_WEEKDAYS_FULL = ("Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье")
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


# ---------- повторяющиеся дела ----------

EVERY_DAY = tuple(range(7))
WORKDAYS = (0, 1, 2, 3, 4)
WEEKEND = (5, 6)
MORNING = time(8, 0)   # «каждое утро»
EVENING = time(20, 0)  # «каждый вечер»

_WEEKDAYS_PLURAL = {
    "понедельникам": 0, "вторникам": 1, "средам": 2, "четвергам": 3,
    "пятницам": 4, "субботам": 5, "воскресеньям": 6,
}
_ANY_WEEKDAY = _WEEKDAYS | _WEEKDAYS_PLURAL
_W = r"\b(?:" + "|".join(sorted(_ANY_WEEKDAY, key=len, reverse=True)) + r")\b"
_EVERY = r"\bкажд(?:ый|ую|ое|ые)\b"
_RANGE = rf"(?:{_W}\s*[-–—]\s*{_W}|\bсо?\s+{_W}\s+по\s+{_W})"
_DAY_ITEM = rf"(?:{_RANGE}|{_W})"
_DAY_SEP = r"(?:\s*[,/]\s*(?:и\s+)?|\s+и\s+|\s+)(?:(?:в|во|по)\s+)?"
_DAY_LIST_RE = re.compile(
    rf"(?:(?P<every>(?:\bв\s+)?{_EVERY})\s+|(?P<po>\bпо)\s+|\b(?:в|во)\s+)?"
    rf"{_DAY_ITEM}(?:{_DAY_SEP}{_DAY_ITEM})*"
)
# (выражение, дни, время по умолчанию)
_REPEAT_RULES = tuple((re.compile(pattern), days, at) for pattern, days, at in (
    (rf"(?:{_EVERY}\s+утро|\bпо\s+утрам)\b", EVERY_DAY, MORNING),
    (rf"(?:{_EVERY}\s+вечер|\bпо\s+вечерам)\b", EVERY_DAY, EVENING),
    (rf"(?:{_EVERY}\s+(?:будний|рабочий)\s+день|\bпо\s+(?:будням|будним\s+дням|рабочим\s+дням)|\bв\s+будни)\b",
     WORKDAYS, None),
    (rf"(?:{_EVERY}\s+выходные|\bпо\s+выходным(?:\s+дням)?)\b", WEEKEND, None),
    (rf"(?:{_EVERY}\s+день|\bежедневно)\b", EVERY_DAY, None),
))
# Дни не названы: «3 раза в неделю» — бот спросит, какие именно.
_WEEKLY_RE = re.compile(
    r"\b(?:(?:\d|один|два|три|четыре|пять|шесть)\s+)?раза?\s+в\s+неделю\b|\bеженедельно\b"
)
_CLOCK_RE = re.compile(r"(?:\b(?:в|к)\s+)?(?<![\d:.])(\d{1,2}):(\d{2})(?![\d:])")
_HOUR_RE = re.compile(
    r"(?<!раз )\bв\s+(\d{1,2})(?:\s*(?:часов|часа|час|ч))?"
    r"(?:\s+(утра|дня|вечера|ночи)\b|(?=[\s,;.]*$))"
)


@dataclass(frozen=True)
class Schedule:
    title: str
    days: tuple[int, ...]  # 0 — понедельник; пусто, если дни не названы
    at: time | None
    recurring: bool        # явно повторяется, а не «в пятницу»


def parse_schedule(text: str) -> Schedule:
    """«Тренировка пн, ср, пт 19:00» → название, дни недели и время."""
    rest = " ".join(text.split())
    days: set[int] = set()
    default_at = None
    recurring = False

    for pattern, rule_days, rule_at in _REPEAT_RULES:
        if m := pattern.search(_plain(rest)):
            rest = _cut(rest, m)
            days.update(rule_days)
            default_at = default_at or rule_at
            recurring = True
    if m := _WEEKLY_RE.search(_plain(rest)):
        rest = _cut(rest, m)
        recurring = True
    matches = list(_DAY_LIST_RE.finditer(_plain(rest)))
    if matches:
        # «со среды на пятницу» — не список: берём самое длинное перечисление.
        m = max(matches, key=lambda m: len(_days_in(m[0])[0]))
        found, has_range = _days_in(m[0])
        words = re.findall(r"\w+", m[0])
        recurring = recurring or bool(
            m["every"] or has_range or len(found) > 1
            or any(w in _WEEKDAYS_PLURAL for w in words)
            or (m["po"] and words[-1] in _WEEKDAYS_SHORT)
        )
        days.update(found)
        rest = _cut(rest, m)

    at, rest = _take_time(rest)
    return Schedule(_clean_schedule_title(rest), tuple(sorted(days)), at or default_at, recurring)


_COUNTER_RE = re.compile(r"\b(\d{1,6})\s+раза?\b(?!\s+в\s+недел)")
MIN_COUNTER = 5
MAX_COUNTER = 100_000


def counter_target(title: str) -> int | None:
    """«Истигфар 100 раз» → 100. «3 раза в неделю» и малые числа — не счётчик."""
    for m in _COUNTER_RE.finditer(title.casefold()):
        if MIN_COUNTER <= int(m[1]) <= MAX_COUNTER:
            return int(m[1])
    return None


def parse_time(text: str) -> time | None:
    """Ответ на вопрос «во сколько?»: «20:00», «20.30», «в 8 вечера», «20»."""
    text = re.sub(r"^(\d{1,2})\.(\d{2})$", r"\1:\2", _plain(" ".join(text.split())))
    for variant in (text, f"в {text}"):
        at, rest = _take_time(variant)
        if at is not None and not rest.strip(" .,"):
            return at
    return None


def _plain(text: str) -> str:
    """Для поиска; длина строки не меняется."""
    return text.lower().replace("ё", "е")


def _cut(text: str, m: re.Match) -> str:
    return f"{text[:m.start()]} {text[m.end():]}".strip()


def _days_in(text: str) -> tuple[set[int], bool]:
    days, has_range = set(), False
    for m in re.finditer(_DAY_ITEM, text):
        found = [_ANY_WEEKDAY[w] for w in re.findall(_W, m[0])]
        if len(found) == 2:
            has_range = True
            first, last = found
            days.update((first + i) % 7 for i in range((last - first) % 7 + 1))
        else:
            days.update(found)
    return days, has_range


def _take_time(text: str) -> tuple[time | None, str]:
    plain = _plain(text)
    if m := _CLOCK_RE.search(plain):
        hour, minute = int(m[1]), int(m[2])
    elif m := _HOUR_RE.search(plain):
        hour, minute = int(m[1]), 0
        if m[2] in ("дня", "вечера") and hour < 12:
            hour += 12
        elif m[2] in ("ночи", "утра") and hour == 12:
            hour = 0
    else:
        return None, text
    if hour > 23 or minute > 59:
        return None, text
    return time(hour, minute), _cut(text, m)


def _clean_schedule_title(text: str) -> str:
    text = re.sub(r"\s+([,;])", r"\1", " ".join(text.split()))
    text = re.sub(r"([,;])[\s,;]+", r"\1 ", text).strip(" ,;:—–-.")
    return text[:1].upper() + text[1:]


def format_days(days: tuple[int, ...]) -> str:
    named = {EVERY_DAY: "каждый день", WORKDAYS: "по будням", WEEKEND: "по выходным"}
    return named.get(tuple(days)) or ", ".join(_WEEKDAYS_SHORT[d] for d in days)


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


def format_at(dt: datetime, now: datetime) -> str:
    """«сегодня в 18:00», «завтра в 10:00», «пт, 25 декабря в 18:00»."""
    dt, now = dt.astimezone(TZ), now.astimezone(TZ)
    word = {-1: "вчера", 0: "сегодня", 1: "завтра"}.get((dt.date() - now.date()).days)
    if word is None:
        word = format_dt(dt, now).rsplit(",", 1)[0]
    return f"{word} в {dt:%H:%M}"


def format_range(start: date, end: date) -> str:
    """«14–20 декабря», «28 декабря – 3 января»."""
    if start.month == end.month:
        return f"{start.day}–{end.day} {_MONTHS_GEN[end.month - 1]}"
    return f"{start.day} {_MONTHS_GEN[start.month - 1]} – {end.day} {_MONTHS_GEN[end.month - 1]}"


def month_name(month: int, case: str = "nom") -> str:
    """«декабрь» (nom) или «декабрю» (dat: «к декабрю»)."""
    return (_MONTHS_DAT if case == "dat" else _MONTHS_NOM)[month - 1]


_FASTING_RE = re.compile(r"(?<!\w)пост(?!\w)", re.IGNORECASE)
_SOCIAL = ("инст", "телеграм", "тикток", "канал", "блог", "linkedin", "линкедин")


def has_post_word(title: str) -> bool:
    """В названии есть слово «пост» целиком (не «поставить», не «посты»)."""
    return bool(_FASTING_RE.search(title))


def is_fasting(title: str) -> bool:
    """Дело про пост (Рамадан, понедельник и четверг), а не про пост в соцсети."""
    low = title.casefold()
    return has_post_word(title) and not any(word in low for word in _SOCIAL)


def weekday_name(day: date) -> str:
    return _WEEKDAYS_SHORT[day.weekday()].capitalize()


def format_day(day: date) -> str:
    """«Вторник, 30 декабря» — заголовок картинки дня."""
    return f"{_WEEKDAYS_FULL[day.weekday()]}, {day.day} {_MONTHS_GEN[day.month - 1]}"


def format_in(delta: timedelta) -> str:
    """Срок для фразы «через …»: «3 часа», «5 часов 20 минут», «40 минут»."""
    total_min = max(1, round(delta.total_seconds() / 60))
    if total_min >= 10:
        # Проверка идёт раз в минуту: «5 часов 59 минут» на деле значит «6 часов».
        total_min = round(total_min / 5) * 5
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


# ---------- задачи раз в месяц ----------

@dataclass(frozen=True)
class Monthly:
    title: str
    day: int      # 1–31
    at: time


# «5 числа», «5-го числа», «5 число»; либо порядковое «5-е» без слова «число».
_MONTH_DAY = (
    r"(?:(?P<d>\d{1,2})(?:-(?:е|го|ое|ого))?\s+числ[оа]|(?P<d2>\d{1,2})-(?:е|го))"
)
_MONTH_TAIL = r"(?:\s+(?:кажд(?:ого|ый)\s+)?месяц(?:а)?)?"
_MONTHLY_RES = tuple(re.compile(p) for p in (
    rf"\bкажд(?:ое|ого)\s+{_MONTH_DAY}{_MONTH_TAIL}",
    rf"(?<![\d-]){_MONTH_DAY}\s+(?:кажд(?:ого|ый)\s+месяц(?:а)?|ежемесячно)\b",
    rf"\b(?:кажд(?:ый|ого)\s+месяц|ежемесячно)\s+(?:(?:в|на)\s+)?{_MONTH_DAY}",
))


def parse_monthly(text: str) -> Monthly | None:
    """«Оплатить интернет каждое 5 число в 12:00» → название, день месяца, время.

    День вне 1–31 не распознаётся. Без времени — как у дедлайна без времени (23:59).
    """
    if sum(1 for line in text.splitlines() if line.strip()) > 1:
        return None  # несколько строк — это список, а не одна задача
    rest = " ".join(text.split())
    for pattern in _MONTHLY_RES:
        m = pattern.search(_plain(rest))
        if m is None:
            continue
        day = int(m["d"] or m["d2"])
        if not 1 <= day <= 31:
            return None
        rest = _cut(rest, m)
        at, rest = _take_time(rest)
        tokens = rest.split()
        while tokens and tokens[-1].lower() in _FILLER:
            tokens.pop()
        return Monthly(_clean_title(tokens), day, at or DEFAULT_TIME)
    return None


def monthly_occurrence(year: int, month: int, day: int, at: time) -> datetime:
    """Дата в месяце; если такого дня нет (31 февраля) — последний день месяца."""
    last = calendar.monthrange(year, month)[1]
    return datetime.combine(date(year, month, min(day, last)), at, tzinfo=TZ)


def next_monthly(day: int, at: time, after: datetime) -> datetime:
    """Ближайшее «день/время» строго позже `after`."""
    after = after.astimezone(TZ)
    year, month = after.year, after.month
    while True:
        candidate = monthly_occurrence(year, month, day, at)
        if candidate > after:
            return candidate
        year, month = (year + 1, 1) if month == 12 else (year, month + 1)


def format_monthly(day: int) -> str:
    return f"каждый месяц, {day} числа"


def format_date(dt: datetime, now: datetime) -> str:
    """«5 января»; год — только если дата далеко (больше 300 дней)."""
    dt, now = dt.astimezone(TZ), now.astimezone(TZ)
    text = f"{dt.day} {_MONTHS_GEN[dt.month - 1]}"
    return text + f" {dt.year}" if abs((dt.date() - now.date()).days) > 300 else text
