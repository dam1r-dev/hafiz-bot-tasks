"""Итоги месяца и сравнение недели с прошлой."""
import asyncio
from datetime import date, datetime, timedelta

import pytest

import bot
import chart
import config
import db
import habits
import parsing
from tests.test_bot import NOW, buttons, chat  # noqa: F401  (chat — фикстура)


def at(year, month, day, hour=9, minute=0):
    return datetime(year, month, day, hour, minute, tzinfo=config.TZ)


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "t.db"))
    db.init_db()


def fill(habit_id, year, month, done, total, first=1):
    """Дни first..first+total-1: первые `done` сделаны, остальные — вопрос без ответа (промах)."""
    for i in range(total):
        status = "done" if i < done else "asked"
        db.mark_habit(habit_id, date(year, month, first + i), status)


def add(title="Таджвид"):
    return db.add_habit(title, "0123456", "20:00", at(2026, 1, 1, 12))


# ---------- календарь ----------

def test_month_weeks_december_and_february():
    assert habits.month_weeks(*habits.month_range(2026, 12)) == [
        (date(2026, 12, 1), date(2026, 12, 6)), (date(2026, 12, 7), date(2026, 12, 13)),
        (date(2026, 12, 14), date(2026, 12, 20)), (date(2026, 12, 21), date(2026, 12, 27)),
        (date(2026, 12, 28), date(2026, 12, 31)),
    ]
    feb = habits.month_weeks(*habits.month_range(2026, 2))  # 1 февраля — воскресенье
    assert feb[0] == (date(2026, 2, 1), date(2026, 2, 1)) and feb[-1] == (date(2026, 2, 23), date(2026, 2, 28))
    assert habits.month_range(2028, 2)[1] == date(2028, 2, 29)
    assert habits._range_label(date(2026, 2, 1), date(2026, 2, 1)) == "1"
    assert habits._range_label(date(2026, 12, 7), date(2026, 12, 13)) == "7–13"


def test_prev_month_wraps_year():
    assert habits.prev_month(2027, 1) == (2026, 12) and habits.prev_month(2026, 3) == (2026, 2)


def test_month_names_cases():
    assert parsing.month_name(12) == "декабрь"
    assert [parsing.month_name(m, "dat") for m in (1, 3, 5, 8, 11)] == \
        ["январю", "марту", "маю", "августу", "ноябрю"]


# ---------- подпись ----------

def two_habits():
    add("Таджвид"), add("Чтение")
    fill(1, 2026, 12, 28, 31)
    fill(2, 2026, 12, 9, 31)


def test_caption_best_weakest_and_total(base):
    two_habits()
    text, done, planned = habits.month_caption(2026, 12, at(2027, 1, 1))
    assert (done, planned) == (37, 62)
    assert text.startswith("📊 <b>Итоги месяца</b> · декабрь\n\n")
    assert "Всего: 37 из 62 (60%)" in text
    assert "🏆 Лучше всего: Таджвид, 28 из 31 (90%)" in text
    assert "🌱 Подтянуть: Чтение, 9 из 31 (29%)" in text


def test_caption_no_best_weakest_rules(base):
    add("Таджвид")
    fill(1, 2026, 12, 28, 31)
    assert "Лучше всего" not in habits.month_caption(2026, 12, at(2027, 1, 1))[0]  # одно дело
    add("Чтение")
    fill(2, 2026, 12, 28, 31)
    assert "Подтянуть" not in habits.month_caption(2026, 12, at(2027, 1, 1))[0]  # одинаково
    db.delete_habit(2)
    add("Коран")
    fill(3, 2026, 12, 1, 2)  # плана меньше 3 дней — в рейтинг не входит, в сумму входит
    text, done, planned = habits.month_caption(2026, 12, at(2027, 1, 1))
    assert (done, planned) == (29, 33) and "Лучше всего" not in text


def test_caption_tasks_count(base):
    add()
    fill(1, 2026, 12, 20, 31)
    db.add_task("А", at(2026, 12, 1)), db.add_task("Б", at(2026, 12, 1)), db.add_task("В", at(2026, 12, 1))
    db.set_done(1, at(2026, 12, 10, 12)), db.set_done(2, at(2026, 12, 31, 23, 30))
    db.set_done(3, at(2027, 1, 1, 0, 30))  # уже январь
    assert "✅ Задач закрыто: 2" in habits.month_caption(2026, 12, at(2027, 1, 1))[0]


@pytest.mark.parametrize("nov_done, line", [
    (24, "📈 +10 п.п. к ноябрю"), (30, "📉 −10 п.п. к ноябрю"), (27, "➡️ без изменений к ноябрю"),
])
def test_caption_comparison(base, nov_done, line):
    add()
    fill(1, 2026, 11, nov_done, 30)  # 80%, 100% или 90%
    fill(1, 2026, 12, 28, 31)        # 90%
    assert line in habits.month_caption(2026, 12, at(2027, 1, 1))[0]


def test_caption_comparison_to_january_from_december(base):
    add()
    fill(1, 2026, 12, 20, 31)
    fill(1, 2027, 1, 31, 31)
    assert "📈 +35 п.п. к декабрю" in habits.month_caption(2027, 1, at(2027, 2, 1))[0]


def test_caption_no_previous_data_and_no_data(base):
    add()
    fill(1, 2026, 12, 28, 31)
    text = habits.month_caption(2026, 12, at(2027, 1, 1))[0]
    assert "п.п." not in text and "без изменений" not in text
    assert habits.month_caption(2026, 10, at(2027, 1, 1)) is None
    assert habits.month_caption(2027, 3, at(2027, 1, 1)) is None  # месяц ещё не начался
    assert habits.month_chart(2026, 10, at(2027, 1, 1)) is None


def test_caption_current_month_to_date(base):
    add()
    fill(1, 2026, 12, 14, 15)
    text, done, planned = habits.month_caption(2026, 12, at(2026, 12, 16, 12))
    assert "(по 16.12)" in text and (done, planned) == (14, 15)  # сегодня без ответа — не промах


def test_chart_points_per_week(base, monkeypatch):
    add()
    fill(1, 2026, 12, 20, 31)
    seen = {}
    real = chart.render_month

    def spy(points, title, subtitle):
        seen["points"], seen["title"] = points, title
        return real(points, title, subtitle)

    monkeypatch.setattr(chart, "render_month", spy)
    image, caption = habits.month_chart(2026, 12, at(2027, 1, 1))
    assert image.startswith(b"\x89PNG") and caption.startswith("📊")
    assert seen["title"] == "Декабрь 2026"
    assert [p.label for p in seen["points"]] == ["1–6", "7–13", "14–20", "21–27", "28–31"]
    assert [p.planned for p in seen["points"]] == [6, 7, 7, 7, 4]
    assert sum(p.done for p in seen["points"]) == 20


def test_chart_month_to_date_has_future_weeks(base, monkeypatch):
    add()
    fill(1, 2026, 12, 9, 9)
    seen = {}
    real = chart.render_month
    monkeypatch.setattr(chart, "render_month", lambda p, t, s: seen.update(points=p) or real(p, t, s))
    habits.month_chart(2026, 12, at(2026, 12, 10))
    assert [p.planned for p in seen["points"]] == [6, 3, None, None, None]


# ---------- отправка раз в месяц ----------

def monthly(moment):
    out = []

    async def send(text, image):
        assert image.startswith(b"\x89PNG")
        out.append(text)

    sent = asyncio.run(habits.check_monthly(moment, send))
    return out, sent


def test_monthly_window_once_and_december_to_january(base):
    add()
    fill(1, 2026, 12, 25, 31)
    assert monthly(at(2026, 12, 31, 10))[0] == []             # не 1-е число
    assert monthly(at(2027, 1, 1, 8, 59))[0] == []
    assert monthly(at(2027, 1, 1, 12))[0] == []
    out, sent = monthly(at(2027, 1, 1))
    assert sent and len(out) == 1 and "декабрь" in out[0]
    assert db.get_meta("last_monthly") == "2026-12"
    assert monthly(at(2027, 1, 1, 9, 1))[0] == [] and monthly(at(2027, 1, 2))[0] == []


@pytest.mark.parametrize("day, expected", [(2, 1), (3, 1), (4, 0)])
def test_monthly_late_start(base, day, expected):
    add()
    fill(1, 2026, 12, 25, 31)
    assert len(monthly(at(2027, 1, day))[0]) == expected


def test_monthly_without_data_sends_nothing(base):
    add()
    out, sent = monthly(at(2027, 1, 1))
    assert out == [] and not sent
    assert db.get_meta("last_monthly") == "2026-12"  # не пересчитываем каждую минуту


def test_monthly_february(base):
    add()
    fill(1, 2027, 2, 20, 28)
    out, _ = monthly(at(2027, 3, 1))
    assert len(out) == 1 and "· февраль" in out[0] and "20 из 28" in out[0]


def test_monthly_retry_after_failure(base):
    add()
    fill(1, 2026, 12, 25, 31)

    async def broken(text, image):
        raise RuntimeError("нет сети")

    assert not asyncio.run(habits.check_monthly(at(2027, 1, 1), broken))
    assert db.get_meta("last_monthly") is None
    assert len(monthly(at(2027, 1, 1, 9, 1))[0]) == 1


def test_weekly_and_monthly_same_morning(chat, monkeypatch):  # noqa: F811
    add()
    fill(1, 2027, 1, 31, 31)  # 1 февраля 2027 — понедельник
    monkeypatch.setattr(bot, "now", lambda: at(2027, 2, 1))

    class Context:
        bot = chat.app.bot

    chat.telegram.calls.clear()
    chat.loop.run_until_complete(bot.reminder_job(Context))
    captions = [p["caption"] for name, p in chat.telegram.calls if name == "sendPhoto"]
    assert len(captions) == 3  # и утренняя картинка дня
    assert captions[0].startswith("📊 <b>Итоги недели</b>")
    assert captions[1].startswith("📊 <b>Итоги месяца</b> · январь")


def test_failed_monthly_does_not_block_digest(chat, monkeypatch):  # noqa: F811
    add()
    fill(1, 2026, 12, 25, 31)
    db.add_task("Отчёт", at(2027, 1, 1, 8))
    db.set_deadline(1, at(2027, 1, 1, 18), 9)
    monkeypatch.setattr(bot, "now", lambda: at(2027, 1, 1))
    chat.telegram.fail = {"sendPhoto"}

    class Context:
        bot = chat.app.bot

    chat.telegram.calls.clear()
    chat.loop.run_until_complete(bot.reminder_job(Context))
    texts = [p.get("text", "") for name, p in chat.telegram.calls if name == "sendMessage"]
    assert any("Доброе утро" in t for t in texts)
    assert db.get_meta("last_monthly") is None


# ---------- кнопка «Месяц» ----------

def test_month_button(chat):  # noqa: F811
    chat.say("Таджвид каждый день 20:00")
    chat.press("hmonth")
    assert chat.alert() == "В этом месяце пока нечего считать."
    fill(1, 2026, 12, 14, 15)
    chat.telegram.calls.clear()
    chat.press("hmonth")
    photo = next(p for name, p in chat.telegram.calls if name == "sendPhoto")
    assert photo["caption"].startswith("📊 <b>Итоги месяца</b> · декабрь (по 16.12)")
    assert buttons(chat.press("hstats"))["🗓 Месяц"] == "hmonth"


# ---------- неделя к прошлой ----------

def week_marks(habit_id, start, statuses):
    for i, status in enumerate(statuses):
        db.mark_habit(habit_id, start + timedelta(days=i), status)


D = "done"
M = "asked"  # вопрос без ответа за прошедший день — промах


def test_weekly_text_comparison(base):
    add()
    week_marks(1, date(2026, 12, 7), [D, D, D, D, M, M, M])      # 4/7 = 57%
    week_marks(1, date(2026, 12, 14), [D, D, D, D, D, D, M])     # 6/7 = 86%
    text = habits.weekly_report(at(2026, 12, 21))
    assert "📈 +29 п.п. к прошлой неделе" in text


def test_weekly_text_worse_same_and_missing(base):
    add()
    week_marks(1, date(2026, 12, 7), [D] * 7)
    week_marks(1, date(2026, 12, 14), [D, D, D, D, M, M, M])
    assert "📉 −43 п.п. к прошлой неделе" in habits.weekly_report(at(2026, 12, 21))
    week_marks(1, date(2026, 12, 14), [D] * 7)
    assert "➡️ как на прошлой неделе" in habits.weekly_report(at(2026, 12, 21))
    db.delete_habit(1)
    week_marks(add(), date(2026, 12, 14), [D] * 7)
    assert "п.п." not in habits.weekly_report(at(2026, 12, 21))  # прошлой недели нет


def compare(now, start=date(2026, 12, 14)):
    days = habits.week_days(start, now)
    return habits.week_compare(start, days, now)


def test_unfinished_week_compares_same_days(base):
    add()
    week_marks(1, date(2026, 12, 7), [D, M, D, D, D, D, D])      # пн–вт: 1/2
    week_marks(1, date(2026, 12, 14), [D, D])                    # пн–вт: 2/2
    result = compare(at(2026, 12, 16, 12))                       # среда днём
    assert result.delta == 50
    assert [d.planned is not None for d in result.previous] == [True, True] + [False] * 5


def test_unfinished_week_today_counts_after_evening(base):
    add()
    week_marks(1, date(2026, 12, 7), [D, D, M, D, D, D, D])
    week_marks(1, date(2026, 12, 14), [D, D, D])
    assert compare(at(2026, 12, 16, 21, 59)).delta == 0           # пн–вт: 100% и 100%
    assert compare(at(2026, 12, 16, 22)).delta == 33              # + среда: 100% и 67%


def test_week_compare_none_cases(base):
    add()
    week_marks(1, date(2026, 12, 14), [D])
    assert compare(at(2026, 12, 14, 12)) is None   # понедельник: сравнивать нечего
    assert compare(at(2026, 12, 16, 12)) is None   # прошлой недели нет


def test_chart_with_and_without_previous():
    P = chart.Point
    week = [P("Пн", "14.12", 4, 5), P("Вт", "15.12", 3, 5), P("Ср", "16.12", 0, 0), P("Чт", "17.12", 5, 6)]
    prev = [P("Пн", "", 3, 5), P("Вт", "", 5, 5), P("Ср", "", 4, 6), P("Чт", "", 2, 6)]
    plain = chart.render_week(week, "Неделя", "тест")
    empty = [P(p.label, "", 0, None) for p in prev]
    assert chart.render_week(week, "Неделя", "тест", empty, None) == plain  # без данных — как раньше
    assert chart.render_week(week, "Неделя", "тест", prev, 12) != plain
    for delta in (12, 0, -5):
        assert chart.render_week(week, "Неделя", "тест", prev, delta).startswith(b"\x89PNG")


def test_week_chart_button_with_previous_week(chat):  # noqa: F811
    chat.say("Таджвид каждый день 20:00")
    week_marks(1, date(2026, 12, 7), [D] * 7)
    week_marks(1, date(2026, 12, 14), [D, D])
    chat.telegram.calls.clear()
    chat.press("hchart")
    assert any(name == "sendPhoto" for name, _ in chat.telegram.calls)
