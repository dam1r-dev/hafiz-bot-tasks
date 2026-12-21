from datetime import datetime, timedelta

import pytest

from config import TZ
from parsing import format_dt, format_in, format_remaining, format_when, parse_deadline, plural, split_task, urgency

# Среда, 16 декабря 2026, 12:00
WED = datetime(2026, 12, 16, 12, 0, tzinfo=TZ)
FRI = datetime(2026, 12, 18, 12, 0, tzinfo=TZ)


def dt(y, m, d, h=23, mi=59):
    return datetime(y, m, d, h, mi, tzinfo=TZ)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("17.12", dt(2026, 12, 17)),
        ("17.12 18:00", dt(2026, 12, 17, 18, 0)),
        ("17.12 в 18:00", dt(2026, 12, 17, 18, 0)),
        ("17 декабря 18:00", dt(2026, 12, 17, 18, 0)),
        ("17 декабря", dt(2026, 12, 17)),
        ("17 Дек 9:30", dt(2026, 12, 17, 9, 30)),
        ("пятница", dt(2026, 12, 18)),
        ("в пятницу 18:00", dt(2026, 12, 18, 18, 0)),
        ("понедельник", dt(2026, 12, 21)),
        ("завтра", dt(2026, 12, 17)),
        ("18:00 завтра", dt(2026, 12, 17, 18, 0)),
        ("к пятнице", dt(2026, 12, 18)),
        ("до субботы", dt(2026, 12, 19)),
        ("10.01", dt(2027, 1, 10)),              # уже прошло в этом году → следующий
        ("5 января 10:00", dt(2027, 1, 5, 10, 0)),
        ("17.12.2027", dt(2027, 12, 17)),
    ],
)
def test_parse_ok(text, expected):
    assert parse_deadline(text, WED) == expected


def test_friday_on_friday_is_next_week():
    assert parse_deadline("пятница", FRI) == dt(2026, 12, 25)


def test_default_time_is_2359():
    result = parse_deadline("20.12", WED)
    assert (result.hour, result.minute) == (23, 59)


def test_result_is_in_almaty():
    assert parse_deadline("20.12", WED).utcoffset() == timedelta(hours=5)


@pytest.mark.parametrize(
    "text",
    ["", "абракадабра", "31.02", "17.13", "17.12 25:00", "17.12 18:61",
     "32 декабря", "17 непонятного", "через неделю", "18:00", "17.12 18:00 лишнее"],
)
def test_parse_rejects(text):
    assert parse_deadline(text, WED) is None


def test_format_dt():
    assert format_dt(dt(2026, 12, 18, 18, 0), WED) == "пт, 18 декабря, 18:00"
    assert format_dt(dt(2027, 1, 5, 10, 0), WED) == "вт, 5 января 2027, 10:00"


def test_format_remaining():
    assert format_remaining(timedelta(days=2, hours=5, minutes=3)) == "2 д 5 ч"
    assert format_remaining(timedelta(hours=3, minutes=10)) == "3 ч 10 мин"
    assert format_remaining(timedelta(minutes=15)) == "15 мин"
    assert format_remaining(timedelta(minutes=-1)) == "просрочено"


def test_plural():
    forms = ("день", "дня", "дней")
    assert [plural(n, forms) for n in (1, 2, 5, 11, 21, 22, 25)] == [
        "день", "дня", "дней", "дней", "день", "дня", "дней"]


@pytest.mark.parametrize(
    "text, title, deadline",
    [
        ("Сдать отчёт завтра 17:00", "Сдать отчёт", dt(2026, 12, 17, 17, 0)),
        ("Позвонить в банк в пятницу", "Позвонить в банк", dt(2026, 12, 18)),
        ("Курсовая до 20 декабря в 18:00", "Курсовая", dt(2026, 12, 20, 18, 0)),
        ("Курсовая, 20.12", "Курсовая", dt(2026, 12, 20)),
        ("завтра сдать отчёт", "сдать отчёт", dt(2026, 12, 17)),
        ("завтра сдать отчёт в 17:00", "сдать отчёт", dt(2026, 12, 17, 17, 0)),
        ("завтра 17:00 сдать отчёт", "сдать отчёт", dt(2026, 12, 17, 17, 0)),
        ("Купить молоко", "Купить молоко", None),
        ("Купить 5 марок", "Купить 5 марок", None),
        ("Встреча в 18:00", "Встреча в 18:00", None),   # день не назван — не угадываем
        ("завтра 17:00", "", dt(2026, 12, 17, 17, 0)),
    ],
)
def test_split_task(text, title, deadline):
    assert split_task(text, WED) == (title, deadline)


def test_format_when():
    assert format_when(dt(2026, 12, 16, 18, 0), WED) == "сегодня, 18:00"
    assert format_when(dt(2026, 12, 17, 9, 0), WED) == "завтра, 09:00"
    assert format_when(dt(2026, 12, 18, 9, 0), WED) == "пт, 18 декабря, 09:00"


def test_format_in():
    assert format_in(timedelta(hours=3)) == "3 часа"
    assert format_in(timedelta(hours=2, minutes=59, seconds=40)) == "3 часа"
    assert format_in(timedelta(hours=5, minutes=20)) == "5 часов 20 минут"
    assert format_in(timedelta(minutes=21)) == "20 минут"
    assert format_in(timedelta(minutes=7)) == "7 минут"
    assert format_in(timedelta(hours=5, minutes=59, seconds=20)) == "6 часов"


def test_urgency():
    marks = [urgency(WED + timedelta(hours=h), WED) for h in (-1, 23, 48, 100)]
    assert marks == ["‼️", "🔴", "🟡", "🟢"]
    assert urgency(None, WED) == "⚪️"
