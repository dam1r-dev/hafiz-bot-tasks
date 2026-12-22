from datetime import date

import pytest

import sun

# Казахстан с марта 2024 года — UTC+5 круглый год.


def test_sunset_winter_and_summer():
    winter, summer = sun.sunset(date(2026, 12, 21)), sun.sunset(date(2026, 6, 21))
    assert winter.utcoffset().total_seconds() == 5 * 3600
    assert (16, 15) <= (winter.hour, winter.minute) <= (16, 30)
    assert (19, 35) <= (summer.hour, summer.minute) <= (19, 42)


def test_sunset_is_aware_and_in_local_zone():
    moment = sun.sunset(date(2026, 3, 20))
    assert moment.tzinfo is not None and moment.date() == date(2026, 3, 20)
    assert (17, 55) <= (moment.hour, moment.minute) <= (18, 15)  # около равноденствия


@pytest.mark.parametrize("day", [date(2026, 1, 1), date(2026, 12, 31), date(2028, 2, 29)])
def test_sunset_all_year_is_evening(day):
    assert 15 <= sun.sunset(day).hour <= 20 and sun.sunset(day).date() == day


def test_sunset_moves_later_into_summer():
    assert sun.sunset(date(2026, 12, 21)) .time() < sun.sunset(date(2026, 3, 21)).time() \
        < sun.sunset(date(2026, 6, 21)).time()
