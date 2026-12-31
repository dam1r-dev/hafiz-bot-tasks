import asyncio
from datetime import date, datetime, time, timedelta

import pytest

import bot
import config
import db
import habits
import keyboards as kb
import parsing
import reminders
from tests.test_bot import NOW, buttons, chat  # noqa: F401  (chat — фикстура)

ALL = parsing.EVERY_DAY


@pytest.mark.parametrize("text, title, days, at", [
    ("Таджвид каждый день 20:00", "Таджвид", ALL, time(20)),
    ("каждый день в 21:00 почитать книгу", "Почитать книгу", ALL, time(21)),
    ("Тренировка пн, ср, пт в 19:00", "Тренировка", (0, 2, 4), time(19)),
    ("Тренировка понедельник среда и пятница 18:30", "Тренировка", (0, 2, 4), time(18, 30)),
    ("Тренировка в понедельник, в среду, в пятницу", "Тренировка", (0, 2, 4), None),
    ("Английский по будням в 8 вечера", "Английский", (0, 1, 2, 3, 4), time(20)),
    ("Бег пн-пт 7:00", "Бег", (0, 1, 2, 3, 4), time(7)),
    ("Коран с понедельника по пятницу в 6 утра", "Коран", (0, 1, 2, 3, 4), time(6)),
    ("Уборка по субботам", "Уборка", (5,), None),
    ("Звонить маме каждую пятницу", "Звонить маме", (4,), None),
    ("Зарядка каждое утро", "Зарядка", ALL, time(8)),
    ("Тренировка 3 раза в неделю", "Тренировка", (), None),
])
def test_recurring(text, title, days, at):
    assert parsing.parse_schedule(text) == parsing.Schedule(title, days, at, True)


@pytest.mark.parametrize("text", [
    "Сдать отчёт в пятницу 18:00", "Перенести встречу со среды на пятницу",
    "Поехать в горы в выходные", "Купить 5 марок завтра", "Полив раз в 2 дня",
])
def test_one_off_is_not_recurring(text):
    assert not parsing.parse_schedule(text).recurring


def test_parse_time():
    assert parsing.parse_time("20.30") == time(20, 30)
    assert parsing.parse_time("20") == time(20)
    assert parsing.parse_time("7 утра") == time(7)
    assert parsing.parse_time("25") is None
    assert parsing.parse_time("вечером") is None


# ---------- цикл напоминаний ----------

@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "t.db"))
    db.init_db()


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=config.TZ)


def tick(moment):
    out = []

    async def send(ask):
        out.append(ask.text)

    asyncio.run(habits.check_and_send(moment, send))
    return out


def test_asks_once_then_next_day(base):
    db.add_habit("Таджвид", "0123456", "19:00", at(16, 12))
    assert tick(at(16, 18, 59)) == []
    assert "Пора" in tick(at(16, 19))[0]
    assert tick(at(16, 19, 1)) == []
    assert tick(at(16, 20)) == tick(at(16, 21)) == []
    assert "Пора" in tick(at(17, 19))[0]


def test_follow_up_only_after_later(base):
    db.add_habit("Таджвид", "0123456", "19:00", at(16, 12))
    tick(at(16, 19))
    db.mark_habit(1, date(2026, 12, 16), "asked", at(16, 20, 30))  # кнопка «+1 ч»
    assert tick(at(16, 20, 29)) == []
    assert "Уже сделано?" in tick(at(16, 20, 30))[0]
    assert tick(at(16, 21, 30)) == []


def test_answer_stops_reminders(base):
    db.add_habit("Таджвид", "0123456", "19:00", at(16, 12))
    tick(at(16, 19))
    db.mark_habit(1, date(2026, 12, 16), "done")
    assert tick(at(16, 20)) == []
    db.save_habit_ask(1, date(2026, 12, 16), at(16, 21))  # ответ пришёл во время отправки
    assert tick(at(16, 21)) == []


def test_only_on_chosen_days(base):
    db.add_habit("Тренировка", "024", "19:00", at(16, 12))  # 16.12 — среда
    fired = [d for d in range(16, 24) if tick(at(d, 19))]
    assert fired == [16, 18, 21, 23]


def test_time_already_passed_starts_next_day(base):
    db.add_habit("Таджвид", "0123456", "10:00", at(16, 12))
    assert tick(at(16, 12, 1)) == []
    assert len(tick(at(17, 10))) == 1


def test_night(base):
    db.add_habit("Сухур", "0123456", "05:00", at(16, 12))
    db.add_habit("Чтение", "0123456", "22:30", at(16, 12))
    assert len(tick(at(16, 22, 30))) == 1
    assert tick(at(16, 23, 30)) == []  # ночью вопрос не повторяется
    assert len(tick(at(17, 5))) == 1   # но назначенное время соблюдается


def test_after_downtime(base):
    db.add_habit("Таджвид", "0123456", "19:00", at(16, 12))
    assert tick(at(16, 23, 40)) == []
    assert tick(at(17, 8)) == []
    assert len(tick(at(17, 21))) == 1  # днём опоздавшее доходит


def test_snooze_over_midnight(base):
    db.add_habit("Чтение", "0123456", "22:50", at(16, 12))
    tick(at(16, 23))
    db.mark_habit(1, date(2026, 12, 16), "asked", at(17, 0, 10))
    assert len(tick(at(17, 0, 10))) == 1


def test_failed_send_is_retried(base):
    db.add_habit("Таджвид", "0123456", "19:00", at(16, 12))

    async def broken(ask):
        raise RuntimeError

    assert asyncio.run(habits.check_and_send(at(16, 19), broken)) == 0
    assert len(tick(at(16, 19, 1))) == 1


def test_streak():
    def marks(*statuses):  # от сегодня в прошлое
        return {date(2026, 12, 20) - timedelta(days=i): habits.Mark(s, 1, None)
                for i, s in enumerate(statuses)}

    today = date(2026, 12, 20)
    assert habits.streak(marks("asked", "done", "skipped", "done", "asked", "done"), today) == 2
    assert habits.streak(marks("done", "asked"), today) == 1


def test_digest_with_schedule_only(base):
    db.add_habit("Таджвид", "0123456", "19:00", at(16, 12))
    out = []

    async def send(text, overdue):
        out.append(text)

    asyncio.run(reminders.check_digest(at(17, 9), send))
    assert "Расписание" in out[0] and "• 19:00 Таджвид" in out[0]


# ---------- чат ----------

def test_chat_add_answer_undo(chat):  # noqa: F811
    reply = chat.say("Таджвид <основы> каждый день 20:00")
    assert "Таджвид &lt;основы&gt;" in reply["text"] and "сегодня, 20:00" in reply["text"]
    assert db.list_open_tasks() == []
    today = NOW.date().toordinal()
    reply = chat.press(f"h_done:1:{today}")
    assert "сделано" in reply["text"]
    assert "завтра, 20:00" in chat.press("habit:1")["text"]
    chat.press(buttons(reply)["↩️ Отменить"])
    assert db.habit_log(1) == []  # время ещё не наступило — напоминание придёт


def test_chat_several_lines(chat):  # noqa: F811
    reply = chat.say("Таджвид каждый день 20:00\nТренировка пн, ср, пт 19:00\n\nКнига по выходным 21:00")
    assert len(habits.all_habits()) == 3
    assert "Книга" not in reply["text"].split("Все дела")[0]


def test_chat_asks_days_and_time(chat):  # noqa: F811
    reply = chat.say("Тренировка 3 раза в неделю")
    assert chat.press(buttons(reply)["➡️ Дальше"]) is None and "хотя бы один" in chat.alert()
    for day in ("Пн", "Ср", "Пт"):
        reply = chat.press(buttons(reply)[day])
    reply = chat.press(buttons(reply)["➡️ Дальше"])
    assert "Не понял время" in chat.say("абракадабра")["text"]
    assert "пн, ср, пт, 19:30" in chat.say("19:30")["text"]
    assert buttons(reply)["19:00"] == "h_at:1:1140"


def test_chat_single_weekday(chat):  # noqa: F811
    chat.say("Футбол сб 10:00")
    assert len(db.list_open_tasks()) == 1 and habits.all_habits() == []
    chat.say(kb.MENU_HABITS)
    chat.press("habitnew")
    chat.say("Футбол сб 10:00")
    assert habits.get(1).days == (5,)


def test_chat_edit_by_text(chat):  # noqa: F811
    chat.say("Бег каждый день 7:00")
    chat.press("h_days:1")
    assert "Не понял дни" in chat.say("когда-нибудь")["text"]
    chat.say("вт, чт")
    chat.press("h_time:1")
    chat.say("8 вечера")
    chat.press("h_name:1")
    chat.say("Бег в парке")
    habit = habits.get(1)
    assert (habit.title, habit.days, habit.at) == ("Бег в парке", (1, 3), time(20))


def test_chat_snooze_pause_delete(chat, monkeypatch):  # noqa: F811
    chat.say("Бег каждый день 12:30")
    assert len(tick(at(16, 12, 30))) == 1
    monkeypatch.setattr(bot, "now", lambda: at(16, 12, 40))
    assert "13:40" in chat.press(f"h_later:1:{NOW.date().toordinal()}")["text"]
    assert tick(at(16, 13, 30)) == [] and len(tick(at(16, 13, 40))) == 1
    assert "На паузе" in chat.press("h_pause:1")["text"]
    assert tick(at(17, 12, 30)) == []
    chat.press("h_pause:1")
    assert len(tick(at(17, 12, 30))) == 1
    chat.press("h_delyes:1")
    assert habits.all_habits() == [] and db.habit_log(1) == []
    assert "уже нет" in chat.press("habit:1")["text"]


def test_chat_empty_title_and_stranger(chat):  # noqa: F811
    assert "не вижу дела" in chat.say("каждый день 20:00")["text"]
    assert chat.say("Бег каждый день 7:00", chat_id=7) is None
    assert habits.all_habits() == []


# ---------- статистика ----------

def test_tally_and_weekly_report(base):
    db.add_habit("Таджвид", "0123456", "20:00", at(7, 12))
    db.add_habit("Тренировка", "024", "19:00", at(7, 12))
    db.add_habit("Пауза", "0123456", "19:00", at(7, 12))
    for d in range(14, 21):  # неделя пн 14.12 – вс 20.12
        db.mark_habit(1, date(2026, 12, d), "done" if d != 16 else "asked")
    db.mark_habit(2, date(2026, 12, 14), "done")
    db.mark_habit(2, date(2026, 12, 16), "skipped")
    db.mark_habit(2, date(2026, 12, 18), "done")
    marks = habits.marks_of(1)
    assert habits.tally(marks, date(2026, 12, 14), date(2026, 12, 20), date(2026, 12, 21)) == (6, 7)
    # сегодняшний вопрос без ответа ещё не промах
    assert habits.tally(marks, date(2026, 12, 14), date(2026, 12, 16), date(2026, 12, 16)) == (2, 2)

    text = habits.weekly_report(at(21, 9))
    assert "14.12–20.12" in text
    assert text.index("🏆 2/2 Тренировка") < text.index("🟢 6/7 Таджвид")
    assert "Всего: 8 из 9 (89%)" in text and "Пауза" not in text
    assert "Таджвид, 4 подряд" in text


def test_weekly_once_on_monday_morning(base):
    out = []

    async def send(text, image):
        assert image.startswith(b"\x89PNG")
        out.append(text)

    db.add_habit("Таджвид", "0123456", "20:00", at(7, 12))
    db.mark_habit(1, date(2026, 12, 18), "done")
    assert not asyncio.run(habits.check_weekly(at(20, 10), send))  # воскресенье
    assert not asyncio.run(habits.check_weekly(at(21, 8, 59), send))
    assert asyncio.run(habits.check_weekly(at(21, 9), send))
    assert not asyncio.run(habits.check_weekly(at(21, 9, 1), send))
    assert len(out) == 1 and habits.weekly_report(at(28, 9)) is None


def test_chat_stats(chat):  # noqa: F811
    reply = chat.say("Таджвид каждый день 20:00")
    assert "Пока нечего считать" in chat.press("hstats")["text"]
    chat.press(f"h_done:1:{NOW.date().toordinal()}")
    db.mark_habit(1, NOW.date() - timedelta(days=1), "asked")
    text = chat.press("hstats")["text"]
    assert "Таджвид" in text and "🟡 1/2" in text and "50%" in text
    assert "Неделя: 1/2 · 30 дней: 50%" in chat.press("habit:1")["text"]
    assert buttons(chat.press("habits"))["📊 Статистика"] == "hstats"
    chat.telegram.calls.clear()
    chat.press("hchart")
    photo = next(p for name, p in chat.telegram.calls if name == "sendPhoto")
    assert "Пн 14.12" not in photo["caption"]  # дел ещё не было
    assert "Вт 15.12 · 0/1 · нет: Таджвид" in photo["caption"]
    assert "Ср 16.12 · 1/1 ✅" in photo["caption"]


def test_week_days_and_chart(base):
    import chart

    db.add_habit("Таджвид", "0123456", "20:00", at(7, 12))
    db.add_habit("Тренировка", "024", "19:00", at(7, 12))
    db.mark_habit(1, date(2026, 12, 14), "done")
    db.mark_habit(2, date(2026, 12, 14), "asked")
    db.mark_habit(1, date(2026, 12, 15), "skipped")
    db.mark_habit(1, date(2026, 12, 16), "done")
    days = habits.week_days(date(2026, 12, 14), at(16, 12))  # среда, днём
    assert [(d.done, d.planned) for d in days] == \
        [(1, 2), (0, 0), (1, 2), (0, None), (0, None), (0, None), (0, None)]
    assert days[0].missed == ("Тренировка",)
    text = habits.days_text(days)
    assert text.splitlines() == ["Пн 14.12 · 1/2 · нет: Тренировка", "Ср 16.12 · 1/2"]
    image = chart.render_week(
        [chart.Point("Пн", "14.12", 1, 2), chart.Point("Вт", "15.12", 0, 0),
         chart.Point("Ср", "16.12", 2, 2), chart.Point("Чт", "17.12", 0, None)], "Неделя", "тест")
    assert image.startswith(b"\x89PNG")


def test_weekly_report_long_text_split(chat, monkeypatch):  # noqa: F811
    for i in range(12):
        db.add_habit(f"Очень длинное название дела номер {i} " + "х" * 20, "0123456", "20:00", at(1, 12))
        for d in range(14, 21):
            db.mark_habit(i + 1, date(2026, 12, d), "asked")
    monkeypatch.setattr(bot, "now", lambda: at(21, 9))
    chat.telegram.calls.clear()

    class Context:
        bot = chat.app.bot

    chat.loop.run_until_complete(bot.reminder_job(Context))
    names = [name for name, _ in chat.telegram.calls]
    assert "sendPhoto" in names
    photo = next(p for name, p in chat.telegram.calls if name == "sendPhoto")
    assert photo["caption"].startswith("📊 <b>Итоги недели</b>")
    assert any("По дням" in p.get("text", "") for name, p in chat.telegram.calls if name == "sendMessage")


# ---------- сегодня ----------

def test_chat_today(chat):  # noqa: F811
    assert "ничего нет" in chat.say(kb.MENU_TODAY)["text"]
    chat.say("Таджвид каждый день 20:00\nТренировка пн, ср, пт 19:00\nАзкары каждый день 7:00")
    chat.say("Ифтар сегодня 16:23")
    chat.say("Отчёт завтра 10:00")  # не сегодня — не показывается
    db.add_task("Старое", NOW)
    db.set_deadline(3, NOW - timedelta(days=1), 9)
    db.mark_habit(3, NOW.date(), "done")

    reply = chat.say(kb.MENU_TODAY)
    text = reply["text"]
    assert "Отчёт" not in text and "Сделано 1 из 5" in text
    assert text.index("‼️ Старое") < text.index("✅ <s>07:00 Азкары</s>") \
        < text.index("📌 16:23 Ифтар") < text.index("🔁 19:00 Тренировка") < text.index("🔁 20:00 Таджвид")
    marks = [label for label in buttons(reply) if label != "❌"]
    assert marks[:4] == ["✅ Старое", "✅ 16:23 Ифтар", "✅ 19:00 Тренировка", "✅ 20:00 Таджвид"]

    reply = chat.press(buttons(reply)["✅ 19:00 Тренировка"])
    assert "✅ <s>19:00 Тренировка</s>" in reply["text"] and "Сделано 2 из 5" in reply["text"]
    reply = chat.press(buttons(reply)["✅ 16:23 Ифтар"])
    assert "✅ <s>16:23 Ифтар</s>" in reply["text"] and db.get_task(1)["done_at"]
    for label in ("✅ Старое", "✅ 20:00 Таджвид"):
        reply = chat.press(buttons(reply)[label])
    assert "Сделано 5 из 5, машаАллах! 🎉" in reply["text"]
    assert list(buttons(reply)) == [
        "✏️ Исправить отметку", "🖼 День", "🔕 Тише", "📋 Задачи", "🔁 Расписание", "🤖 Спросить"]


def test_chat_missed(chat):  # noqa: F811
    chat.say("Азкары каждый день 7:00")
    today = NOW.date().toordinal()

    reply = chat.press(f"h_miss:1:{today}")
    assert "не сделано" in reply["text"]
    assert habits.marks_of(1)[NOW.date()].status == "missed"
    card = chat.press("habit:1")
    assert "❌ Сегодня не сделано" in card["text"] and "↩️ Снять отметку" in buttons(card)
    assert habits.next_ask(habits.get(1), habits.marks_of(1), NOW + timedelta(hours=1)) is None
    assert habits.tally(habits.marks_of(1), NOW.date(), NOW.date(), NOW.date()) == (0, 1)
    day = habits.week_days(habits.week_start(NOW.date()), NOW)[NOW.weekday()]
    assert day.missed == ("Азкары",)

    chat.press(buttons(card)["↩️ Снять отметку"])
    reply = chat.say(kb.MENU_TODAY)
    reply = chat.press(buttons(reply)["❌"])
    assert "❌ <s>07:00 Азкары</s>" in reply["text"]
    assert habits.marks_of(1)[NOW.date()].status == "missed"


def test_chat_fix_mark(chat):  # noqa: F811
    chat.say("Азкары каждый день 7:00")
    chat.say("Отчёт сегодня 23:00")
    today = NOW.date().toordinal()

    reply = chat.say(kb.MENU_TODAY)
    assert "✏️ Исправить отметку" not in buttons(reply)
    reply = chat.press(f"t_h:1:{today}")
    reply = chat.press(buttons(reply)["✅ 23:00 Отчёт"])
    reply = chat.press(buttons(reply)["✏️ Исправить отметку"])
    assert list(buttons(reply)) == ["↩️ ✅ 07:00 Азкары", "↩️ ✅ Отчёт", "⬅️ Назад"]

    reply = chat.press(buttons(reply)["↩️ ✅ 07:00 Азкары"])
    assert "Снял отметку" in reply["text"] and "🔁 07:00 Азкары" in reply["text"]
    reply = chat.press(f"t_tu:1")
    assert db.get_task(1)["done_at"] is None and "📌 23:00 Отчёт" in reply["text"]

    chat.press(f"h_done:1:{today}")
    card = chat.press("habit:1")
    assert list(buttons(card))[:2] == ["❌ Не сделал", "↩️ Снять отметку"]
    chat.press(buttons(card)["❌ Не сделал"])
    assert habits.marks_of(1)[NOW.date()].status == "missed"


# ---------- вечерний итог ----------

def asks_at(moment):
    out = []

    async def send(ask):
        out.append(ask)

    asyncio.run(habits.check_and_send(moment, send))
    return out


def evening_at(moment):
    out = []

    async def send(view):
        out.append(view)

    asyncio.run(habits.check_evening(moment, send))
    return out


def test_evening_summary_once_in_window(base):
    for title, days, when in (("Азкары", "0123456", "07:00"), ("Тренировка", "0123456", "19:00"),
                              ("Чтение", "0123456", "22:30"), ("Пауза", "0123456", "08:00"),
                              ("Пятница", "4", "09:00")):
        db.add_habit(title, days, when, at(1, 12))
    db.set_habit_schedule(4, "0123456", "08:00", True, at(1, 12))  # пауза
    db.mark_habit(2, date(2026, 12, 16), "done")
    assert evening_at(at(16, 21, 59)) == []
    [view] = evening_at(at(16, 22))
    assert view.text == ("🌙 <b>Итог дня</b>\nСделано 1 из 3. Осталось отметить:\n"
                         "• 07:00 Азкары\n• 22:30 Чтение")
    assert [i for i, _ in view.items] == [1, 3]  # дело на 22:30 тоже в списке
    assert evening_at(at(16, 22, 1)) == []
    assert len(evening_at(at(17, 22))) == 1  # на следующий день снова


def test_evening_window_and_retry(base):
    db.add_habit("Азкары", "0123456", "07:00", at(1, 12))
    assert evening_at(at(16, 23)) == [] and db.get_meta("last_evening") is None  # окно пропущено

    async def broken(view):
        raise RuntimeError

    assert asyncio.run(habits.check_evening(at(16, 22), broken)) is False
    assert db.get_meta("last_evening") is None
    assert len(evening_at(at(16, 22, 1))) == 1


def test_evening_nothing_left(base):
    db.add_habit("Азкары", "0123456", "07:00", at(1, 12))
    db.add_habit("Пятница", "4", "09:00", at(1, 12))
    db.mark_habit(1, date(2026, 12, 16), "missed")
    assert evening_at(at(16, 22)) == []
    assert db.get_meta("last_evening") == "2026-12-16"
    # счёт: ❌ не считается сделанным
    assert habits.evening_view(date(2026, 12, 16)).text == "🌙 <b>Итог дня</b>\nСделано 0 из 1"


def test_evening_replaces_repeats(base):
    db.add_habit("Чтение", "0123456", "10:00", at(1, 12))
    db.add_habit("Вечернее", "0123456", "22:30", at(1, 12))
    db.add_habit("Утро", "0123456", "08:00", at(1, 12))
    db.save_habit_ask(1, date(2026, 12, 16), at(16, 22, 5))  # ждёт повтор
    assert len(evening_at(at(16, 22))) == 1
    assert tick(at(16, 22, 5)) == []          # повтор и опоздавшее «Утро» не приходят
    assert habits.marks_of(1)[date(2026, 12, 16)].next_at is None
    assert tick(at(16, 22, 29)) == []
    assert "Пора" in tick(at(16, 22, 30))[0]  # своё время ещё впереди — напоминание остаётся


def test_chat_evening_after_midnight(chat):  # noqa: F811
    db.add_habit("Азкары", "0123456", "07:00", at(1, 12))
    db.add_habit("Чтение", "0123456", "21:00", at(1, 12))
    yesterday = NOW.date() - timedelta(days=1)  # бот «уже после полуночи»
    reply = chat.press(f"ev_done:1:{yesterday.toordinal()}")
    assert "Сделано 1 из 2" in reply["text"] and "• 21:00 Чтение" in reply["text"]
    assert "Азкары" not in reply["text"] and buttons(reply)["✅ Чтение"] == f"ev_done:2:{yesterday.toordinal()}"
    assert habits.marks_of(1)[yesterday].status == "done" and NOW.date() not in habits.marks_of(1)
    reply = chat.press(f"ev_miss:2:{yesterday.toordinal()}")
    assert reply["text"] == "🌙 <b>Итог дня</b>\nСделано 1 из 2"
    assert list(buttons(reply)) == ["☀️ Сегодня", "🔁 Расписание"]
    db.mark_habit(2, yesterday, "asked")
    reply = chat.press(f"ev_done:2:{yesterday.toordinal()}")
    assert reply["text"].endswith("Сделано 2 из 2, машаАллах! 🎉")


# ---------- счётчики ----------

TODAY = NOW.date()


def press_counter(chat, data):  # noqa: F811
    return chat.press(data.format(day=TODAY.toordinal()))


def test_auto_target_from_text(chat):  # noqa: F811
    chat.say("Истигфар 100 раз каждый день 21:00")
    chat.say("Тренировка 3 раза в неделю")
    chat.say("Бег 10 раз в неделю")
    chat.say("Чай 4 раза каждый день 9:00")
    assert [habits.get(i).target for i in (1, 2, 3, 4)] == [100, None, None, None]
    assert habits.get(1).title.startswith("Истигфар 100 раз")
    assert parsing.counter_target("Салават 5 раз") == 5


def test_plus_buttons():
    def row(target):
        return [b.text for b in kb.habit_ask(1, TODAY, target).inline_keyboard[0]]

    assert row(100) == ["+10", "+33", "+100"] and row(50) == ["+10", "+33"]
    assert row(7) == ["+1", "+5"] and row(3) == ["+1"]
    rows = kb.habit_ask(1, TODAY, 100).inline_keyboard
    assert [b.text for b in rows[1]] == ["✅ Готово", "❌ Не сделал"]
    assert [b.text for b in rows[2]] == ["⏰ +1 ч", "⏭ Пропуск"]
    assert len(kb.habit_ask(1, TODAY).inline_keyboard) == 2  # без счётчика как раньше


def test_counter_before_time_keeps_reminder(chat):  # noqa: F811
    chat.say("Истигфар 100 раз каждый день 21:00")
    reply = press_counter(chat, "h_addc:1:{day}:10")
    assert "🔢 Счётчик: цель 100 в день, сегодня 10" in reply["text"] and "+33" in buttons(reply)
    mark = habits.marks_of(1)[TODAY]
    assert (mark.status, mark.count, mark.next_at) == ("asked", 10, at(16, 21))
    [text] = tick(at(16, 21))
    assert "Пора" in text and "10/100" in text
    assert "Подряд" not in press_counter(chat, "h_add:1:{day}:33")["text"]
    mark = habits.marks_of(1)[TODAY]
    assert (mark.count, mark.next_at) == (43, None)
    assert tick(at(16, 22)) == []  # сам повторно не спрашивает


def test_counter_reaches_target(chat):  # noqa: F811
    chat.say("Истигфар 100 раз каждый день 21:00")
    reply = press_counter(chat, "h_add:1:{day}:33")
    assert "🔢 33/100" in reply["text"] and "+10" in buttons(reply)
    for _ in range(2):
        reply = press_counter(chat, "h_add:1:{day}:33")
    assert "🔢 99/100" in reply["text"]
    reply = press_counter(chat, "h_add:1:{day}:10")
    assert "сделано" in reply["text"] and "↩️ Отменить" in buttons(reply)
    assert "между тобой и Аллахом" in reply["text"]
    mark = habits.marks_of(1)[TODAY]
    assert (mark.status, mark.count) == ("done", 100)  # сверх нормы не считаем
    assert tick(at(16, 21)) == []
    # старое сообщение с кнопками: счёт не растёт, цифр сверх нормы нет
    reply = press_counter(chat, "h_add:1:{day}:100")
    assert habits.marks_of(1)[TODAY].count == 100
    assert "между тобой и Аллахом" in reply["text"] and "200" not in reply["text"]


def test_counter_done_button_and_undo(chat):  # noqa: F811
    chat.say("Истигфар 100 раз каждый день 07:00")
    press_counter(chat, "h_add:1:{day}:10")
    reply = press_counter(chat, "h_done:1:{day}")
    assert habits.marks_of(1)[TODAY].count == 100 and "сделано" in reply["text"]
    chat.press(buttons(reply)["↩️ Отменить"])  # время прошло: строка «asked», счёт с нуля
    mark = habits.marks_of(1)[TODAY]
    assert (mark.status, mark.count) == ("asked", 0)
    press_counter(chat, "h_add:1:{day}:10")
    press_counter(chat, "h_done:1:{day}")
    reply = chat.say(kb.MENU_TODAY)
    chat.press(buttons(reply)["✏️ Исправить отметку"])
    chat.press(f"t_hu:1:{TODAY.toordinal()}")
    assert habits.marks_of(1)[TODAY].count == 0


def test_counter_missed_keeps_count(chat):  # noqa: F811
    chat.say("Истигфар 100 раз каждый день 21:00")
    press_counter(chat, "h_add:1:{day}:33")
    press_counter(chat, "h_miss:1:{day}")
    mark = habits.marks_of(1)[TODAY]
    assert (mark.status, mark.count) == ("missed", 33)
    press_counter(chat, "h_skip:1:{day}")
    assert habits.marks_of(1)[TODAY].count == 33
    card = chat.press("habit:1")
    assert "+10" not in buttons(card)  # день закрыт — плюсов нет


def test_counter_today_screen(chat):  # noqa: F811
    chat.say("Истигфар 100 раз каждый день 21:00")
    chat.say("Азкары каждый день 7:00")
    reply = chat.say(kb.MENU_TODAY)
    assert "🔁 21:00 Истигфар 100 раз\n" in reply["text"] + "\n"  # при нуле без прогресса
    assert buttons(reply)["✅ 21:00 Истигфар 100 раз"] == f"t_hc:1:{TODAY.toordinal()}"
    assert buttons(reply)["❌"] == f"t_hx:1:{TODAY.toordinal()}"
    card = chat.press(buttons(reply)["✅ 21:00 Истигфар 100 раз"])
    assert "+33" in buttons(card) and "✅ Сделано" in buttons(card)
    press_counter(chat, "h_addc:1:{day}:33")
    assert "🔁 21:00 Истигфар 100 раз · 33/100" in chat.say(kb.MENU_TODAY)["text"]
    assert "• 21:00 Истигфар 100 раз · 33/100" in habits.today_lines(NOW)[1]
    assert habits.tally(habits.marks_of(1), TODAY, TODAY, TODAY) == (0, 0)  # частично — не «сделано»


def test_counter_columns_survive_upserts(base):
    db.add_habit("Истигфар 100 раз", "0123456", "21:00", at(1, 12), 100)
    day = date(2026, 12, 16)
    db.mark_habit(1, day, "asked", at(16, 22), count=40)
    db.mark_habit(1, day, "skipped")
    db.mark_habit(1, day, "asked", at(16, 23))
    db.save_habit_ask(1, day, at(16, 23, 30))
    assert habits.marks_of(1)[day].count == 40


def test_chat_set_goal(chat):  # noqa: F811
    chat.say("Азкары каждый день 7:00")
    assert buttons(chat.press("habit:1"))["🔢 Счётчик"] == "h_goal:1"
    assert "Сколько раз в день?" in chat.press("h_goal:1")["text"]
    assert "Нужно целое число" in chat.say("много")["text"]
    assert "Нужно целое число" in chat.say("100001")["text"]
    assert "Цель: 100 в день" in chat.say("100")["text"] and habits.get(1).target == 100
    chat.press("h_goal:1")
    assert "Счётчик убран" in chat.say("0")["text"] and habits.get(1).target is None


def test_migration_old_database(tmp_path, monkeypatch):
    import sqlite3

    path = tmp_path / "old.db"
    monkeypatch.setattr(config, "DB_PATH", str(path))
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE habits (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
            days TEXT NOT NULL DEFAULT '', at TEXT NULL, paused INTEGER NOT NULL DEFAULT 0,
            active_from TEXT NOT NULL);
        CREATE TABLE habit_log (habit_id INTEGER NOT NULL, day TEXT NOT NULL, status TEXT NOT NULL,
            asks INTEGER NOT NULL DEFAULT 0, next_at TEXT NULL, PRIMARY KEY (habit_id, day));
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO habits(title, days, at, active_from) VALUES
            ('Истигфар 100 раз', '0123456', '21:00', '2026-12-01T12:00:00+05:00'),
            ('Тренировка 5 раз в неделю', '024', '19:00', '2026-12-01T12:00:00+05:00'),
            ('Бег 3 раза', '024', '19:00', '2026-12-01T12:00:00+05:00');
        INSERT INTO habit_log(habit_id, day, status, asks) VALUES (1, '2026-12-15', 'done', 1);
    """)
    conn.close()
    db.init_db()
    assert {h.id: h.target for h in habits.all_habits()} == {1: 100, 2: None, 3: None}
    mark = habits.marks_of(1)[date(2026, 12, 15)]
    assert (mark.status, mark.asks, mark.count) == ("done", 1, 0)
    db.set_habit_target(1, None)
    db.init_db()  # повторный запуск ничего не пересчитывает
    assert habits.get(1).target is None


# ---------- одно сообщение для нескольких дел ----------

def friday_pair(when="10:00"):
    db.add_habit("Садака", "4", when, at(1, 12))
    db.add_habit("Купить вкусняшку домой", "4", when, at(1, 12))


def test_group_friday_heading(base):
    friday_pair()
    [ask] = asks_at(at(18, 10))
    assert ask.text == "🕌 <b>Пятница</b>\n• Садака\n• Купить вкусняшку домой"
    assert ask.members == (1, 2) and ask.group
    assert all(m.status == "asked" and m.asks == 1 for m in habits.marks_of(1).values())
    assert asks_at(at(18, 10, 1)) == []


def test_group_regular_heading_and_single(base):
    db.add_habit("Садака", "4", "10:00", at(1, 12))
    db.add_habit("Чтение", "0123456", "10:00", at(1, 12))
    [ask] = asks_at(at(18, 10))
    assert ask.text.startswith("🔔 <b>Пора</b>\n") and ask.group
    db.mark_habit(1, date(2026, 12, 18), "done")
    db.mark_habit(2, date(2026, 12, 18), "done")
    db.add_habit("Один", "0123456", "12:00", at(1, 12))
    [single] = asks_at(at(18, 12))
    assert single.group == 0 and single.members == () and single.text == "🔔 Пора: <b>Один</b>"


def test_group_repeat_is_grouped(base):
    friday_pair()
    [first] = asks_at(at(18, 10))
    assert asks_at(at(18, 11)) == []
    habits.group_later(first.group, at(18, 10))
    [ask] = asks_at(at(18, 11))
    assert ask.text.startswith("❓ <b>Уже сделано?</b>\n") and ask.members == (1, 2)
    db.mark_habit(1, date(2026, 12, 18), "done")
    db.mark_habit(2, date(2026, 12, 18), "asked", at(18, 12))
    [single] = asks_at(at(18, 12))  # осталось одно дело — обычный вопрос
    assert single.group == 0 and single.habit_id == 2 and "Уже сделано?" in single.text


def test_group_failed_send_retried(base):
    friday_pair()

    async def broken(ask):
        raise RuntimeError

    assert asyncio.run(habits.check_and_send(at(18, 10), broken)) == 0
    assert len(asks_at(at(18, 10, 1))) == 1


def test_group_records_are_pruned(base):
    friday_pair()
    habit_list = habits.all_habits()
    for _ in range(habits.GROUP_KEEP + 10):
        habits.make_group(habit_list, date(2026, 12, 18), False)
    assert db.get_meta("grp:1") is None and db.get_meta("grp:10") is None
    assert db.get_meta(f"grp:{habits.GROUP_KEEP + 10}") is not None


def test_chat_group_buttons(chat):  # noqa: F811
    friday_pair()
    [ask] = asks_at(at(18, 10))
    gid, day = ask.group, date(2026, 12, 18)
    reply = chat.press(f"g_done:{gid}:1")
    assert "✅ <s>Садака</s>" in reply["text"] and "• Купить вкусняшку домой" in reply["text"]
    assert list(buttons(reply)) == ["✅ Купить вкусняшку домой", "❌", "⏰ +1 ч"]
    reply = chat.press(buttons(reply)["⏰ +1 ч"])
    assert "Напомню в 13:00" in reply["text"]
    marks = {i: habits.marks_of(i)[day] for i in (1, 2)}
    assert marks[1].status == "done" and marks[2].next_at == NOW + timedelta(hours=1)
    reply = chat.press(f"g_miss:{gid}:2")
    assert "❌ <s>Купить вкусняшку домой</s>" in reply["text"] and "•" not in reply["text"]
    assert list(buttons(reply)) == ["🔁 Расписание"]


def test_chat_group_later_covers_all_open(chat):  # noqa: F811
    friday_pair()
    [ask] = asks_at(at(18, 10))
    chat.press(f"g_later:{ask.group}")
    assert {habits.marks_of(i)[date(2026, 12, 18)].next_at for i in (1, 2)} == {NOW + timedelta(hours=1)}


def test_chat_group_stale_degrades(chat):  # noqa: F811
    friday_pair()
    assert chat.press("g_done:77:1") is None and "устарело" in chat.alert()
    [ask] = asks_at(at(18, 10))
    db.delete_habit(2)
    assert chat.press(f"g_done:{ask.group}:2") is None and "уже нет" in chat.alert()
    reply = chat.press(f"g_done:{ask.group}:1")
    assert "Купить" not in reply["text"] and list(buttons(reply)) == ["🔁 Расписание"]
    db.set_meta(f"grp:{ask.group}", "не json")
    assert chat.press(f"g_later:{ask.group}") is None and "устарело" in chat.alert()


def test_job_sends_one_message_and_replaces(chat, monkeypatch):  # noqa: F811
    friday_pair("14:00")  # после окна утренней сводки
    monkeypatch.setattr(bot, "now", lambda: at(18, 14))

    class Context:
        bot = chat.app.bot

    def run():
        chat.telegram.calls.clear()
        chat.loop.run_until_complete(bot.reminder_job(Context))
        return [p for name, p in chat.telegram.calls if name == "sendMessage"], \
            [p for name, p in chat.telegram.calls if name == "deleteMessage"]

    sent, deleted = run()
    assert len(sent) == 1 and sent[0]["text"].startswith("🕌 <b>Пятница</b>") and deleted == []
    assert list(buttons(sent[0])) == ["✅ Садака", "❌", "✅ Купить вкусняшку домой", "⏰ +1 ч"]  # ❌ в словаре один
    habits.group_later(int(db.get_meta("grp_seq")), at(18, 14))
    monkeypatch.setattr(bot, "now", lambda: at(18, 15))
    sent, deleted = run()
    assert len(sent) == 1 and "Уже сделано?" in sent[0]["text"]
    assert len(deleted) == 1  # прежнее сообщение убрано один раз, хотя ключей два
    assert db.get_meta("msg:habit:1") == db.get_meta("msg:habit:2")


def test_job_evening_then_no_duplicate(chat, monkeypatch):  # noqa: F811
    db.add_habit("Чтение", "0123456", "10:00", at(1, 12))
    monkeypatch.setattr(bot, "now", lambda: at(16, 22))

    class Context:
        bot = chat.app.bot

    chat.telegram.calls.clear()
    chat.loop.run_until_complete(bot.reminder_job(Context))
    sent = [p for name, p in chat.telegram.calls if name == "sendMessage"]
    assert len(sent) == 1 and sent[0]["text"].startswith("🌙 <b>Итог дня</b>")
    assert buttons(sent[0])["✅ Чтение"] == f"ev_done:1:{date(2026, 12, 16).toordinal()}"
