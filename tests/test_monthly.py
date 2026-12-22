"""Задачи раз в месяц: разбор, переносы по месяцам, завершение и возврат."""
import asyncio
import sqlite3
from datetime import datetime, time

import pytest

import bot
import config
import db
import parsing
import reminders
from tests.test_backup import OLD_SCHEMA
from tests.test_bot import NOW, buttons, chat  # noqa: F401  (chat — фикстура)

TZ = config.TZ


def at(y, m, d, h=12, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=TZ)


# ---------- разбор ----------

@pytest.mark.parametrize("text, title, day, when", [
    ("Оплатить интернет каждое 5 число", "Оплатить интернет", 5, time(23, 59)),
    ("Оплатить интернет каждое 5-е число", "Оплатить интернет", 5, time(23, 59)),
    ("Оплатить интернет 5 числа каждого месяца", "Оплатить интернет", 5, time(23, 59)),
    ("Оплатить интернет 5-го числа каждый месяц", "Оплатить интернет", 5, time(23, 59)),
    ("Оплатить интернет каждый месяц 5 числа", "Оплатить интернет", 5, time(23, 59)),
    ("Оплатить интернет ежемесячно 5 числа", "Оплатить интернет", 5, time(23, 59)),
    ("Оплатить интернет каждое 5 число в 12:00", "Оплатить интернет", 5, time(12)),
    ("Оплатить интернет каждое 5-е число 9:30", "Оплатить интернет", 5, time(9, 30)),
    ("каждый месяц 15 числа в 18:00 сдать показания", "сдать показания", 15, time(18)),
    ("Аренда 31-го числа каждого месяца в 10:00", "Аренда", 31, time(10)),
    ("Аренда ежемесячно 1 числа", "Аренда", 1, time(23, 59)),
])
def test_parse_monthly(text, title, day, when):
    assert parsing.parse_monthly(text) == parsing.Monthly(title, day, when)


@pytest.mark.parametrize("text", [
    "Оплатить каждое 0 число", "Оплатить каждое 32 число", "Оплатить 40 числа каждого месяца",
    "Купить хлеб каждый месяц", "Купить хлеб в пятницу", "Сдать отчёт завтра 17:00",
    "Тренировка пн, ср, пт 19:00", "Таджвид каждый день 20:00", "Позвонить 5 числа",
    "Оплатить интернет каждое 5 число\nКупить хлеб завтра",
])
def test_not_monthly(text):
    assert parsing.parse_monthly(text) is None


@pytest.mark.parametrize("text", [
    "Оплатить интернет каждое 5 число в 12:00", "Оплатить интернет ежемесячно 5 числа",
    "Оплатить интернет 5 числа каждого месяца",
])
def test_monthly_is_not_weekly_schedule(text):
    assert not parsing.parse_schedule(text).recurring and bot.schedules_in(text) == []


def test_next_monthly_short_months_and_leap_year():
    last = time(23, 59)
    assert parsing.next_monthly(31, last, at(2026, 1, 31, 23, 59)) == at(2026, 2, 28, 23, 59)
    assert parsing.next_monthly(31, last, at(2026, 2, 28, 23, 59)) == at(2026, 3, 31, 23, 59)
    assert parsing.next_monthly(31, last, at(2026, 3, 31, 23, 59)) == at(2026, 4, 30, 23, 59)
    assert parsing.next_monthly(31, last, at(2028, 1, 31, 23, 59)) == at(2028, 2, 29, 23, 59)
    assert parsing.next_monthly(30, last, at(2028, 1, 30, 23, 59)) == at(2028, 2, 29, 23, 59)
    assert parsing.next_monthly(5, last, at(2026, 12, 5, 23, 59)) == at(2027, 1, 5, 23, 59)
    assert parsing.next_monthly(5, time(12), at(2026, 12, 20)) == at(2027, 1, 5)
    assert parsing.next_monthly(5, time(12), at(2026, 12, 5, 11)) == at(2026, 12, 5)


# ---------- база ----------

@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "t.db"))
    db.init_db()


def monthly(day, planned, title="Интернет", category=None):
    task_id = db.add_task(title, planned)
    db.set_deadline(task_id, planned, 0)
    db.set_repeat(task_id, day, planned)
    if category:
        db.set_task_category(task_id, category)
    return task_id


def open_tasks():
    return sorted(db.list_open_tasks(), key=lambda t: t["id"])


def test_done_creates_next_month(base):
    cat = db.find_category("Работа")["id"]
    first = monthly(5, at(2026, 12, 5), category=cat)
    assert db.set_done(first, at(2026, 12, 5, 13)) is True
    old, new = db.get_task(first), open_tasks()[0]
    assert old["done_at"] and old["next_id"] == new["id"]
    assert new["title"] == "Интернет" and new["category_id"] == cat and new["repeat_day"] == 5
    assert db.from_iso(new["deadline_at"]) == at(2027, 1, 5)
    assert new["last_reminder_at"] is None and new["done_at"] is None
    assert len(db.tasks_done_between(at(2026, 12, 5, 0), at(2026, 12, 6, 0))) == 1  # статистика


def test_done_early_goes_to_next_month_not_same_day(base):
    first = monthly(5, at(2027, 1, 5))
    db.set_done(first, at(2027, 1, 3, 9))
    assert db.from_iso(open_tasks()[0]["deadline_at"]) == at(2027, 2, 5)


def test_done_late_never_creates_past_deadline(base):
    first = monthly(5, at(2027, 1, 5))
    db.set_done(first, at(2027, 3, 10))
    assert db.from_iso(open_tasks()[0]["deadline_at"]) == at(2027, 4, 5)
    second = monthly(5, at(2027, 1, 5), title="Ещё")
    db.set_done(second, at(2027, 1, 20))
    assert db.from_iso(open_tasks()[-1]["deadline_at"]) == at(2027, 2, 5)


def test_moved_deadline_still_follows_repeat_day(base):
    first = monthly(5, at(2027, 1, 5))
    db.set_deadline(first, at(2027, 1, 7, 18), 0)  # перенесли вручную
    db.set_done(first, at(2027, 1, 7, 18))
    assert db.from_iso(open_tasks()[0]["deadline_at"]) == at(2027, 2, 5)


def test_31st_in_short_months_keeps_repeat_day(base):
    first = monthly(31, at(2027, 1, 31, 23, 59))
    db.set_done(first, at(2027, 1, 30))
    second = open_tasks()[0]
    assert db.from_iso(second["deadline_at"]) == at(2027, 2, 28, 23, 59) and second["repeat_day"] == 31
    db.set_done(second["id"], at(2027, 2, 28, 20))
    assert db.from_iso(open_tasks()[0]["deadline_at"]) == at(2027, 3, 31, 23, 59)


def test_double_done_makes_one_copy(base):
    first = monthly(5, at(2026, 12, 5))
    assert db.set_done(first, at(2026, 12, 5)) is True
    assert db.set_done(first, at(2026, 12, 5, 1)) is False
    assert len(open_tasks()) == 1


def test_plain_task_does_not_repeat(base):
    task_id = db.add_task("Разовая", NOW)
    db.set_done(task_id, NOW)
    assert open_tasks() == []


def test_new_copy_gets_normal_reminders(base):
    first = monthly(20, at(2026, 12, 20))
    db.set_done(first, at(2026, 12, 20, 1))
    row = db.tasks_for_reminders()[0]
    assert row["reminder_stage"] == 0
    state = reminders.state_from_row(row)
    assert reminders.next_reminder(state, at(2027, 1, 15, 10)).task_id == row["id"]  # за 5 дней
    assert reminders.next_reminder(state, at(2026, 12, 25, 10)) is None


def test_reopen_removes_untouched_copy(base):
    first = monthly(5, at(2026, 12, 5))
    db.set_done(first, at(2026, 12, 5))
    assert db.reopen_task(first) is True
    assert [t["id"] for t in open_tasks()] == [first] and db.get_task(first)["next_id"] is None
    db.set_done(first, at(2026, 12, 5, 2))  # снова сделали — снова ровно одна копия
    assert len(open_tasks()) == 1


def test_reopen_keeps_touched_copy_without_new_duplicates(base):
    first = monthly(5, at(2026, 12, 5))
    db.set_done(first, at(2026, 12, 5))
    copy = open_tasks()[0]["id"]
    db.rename_task(copy, "Интернет и ТВ")
    db.reopen_task(first)
    assert len(open_tasks()) == 2
    db.set_done(first, at(2026, 12, 5, 3))
    assert [t["id"] for t in open_tasks()] == [copy]  # третьей копии нет


def test_delete_and_stop_repeating(base):
    first = monthly(5, at(2026, 12, 5))
    db.delete_task(first)
    assert db.get_task(first) is None and open_tasks() == []
    second = monthly(5, at(2026, 12, 5))
    db.set_repeat(second, None)
    db.set_done(second, at(2026, 12, 5))
    assert open_tasks() == []


def test_old_database_is_migrated(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SCHEMA)
    conn.execute("INSERT INTO tasks(title, created_at, deadline_at) VALUES "
                 "('Старая', '2026-12-01T10:00:00+06:00', '2026-12-30T10:00:00+06:00')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "DB_PATH", str(path))
    db.init_db()
    db.init_db()  # повторный запуск безопасен
    task = db.get_task(1)
    assert task["title"] == "Старая" and task["repeat_day"] is None and task["next_id"] is None
    db.set_done(1, NOW)
    assert open_tasks() == []


# ---------- чат ----------

def test_chat_create_shows_repeat(chat):
    reply = chat.say("Оплатить интернет каждое 20 число в 12:00")
    task = db.get_task(1)
    assert task["repeat_day"] == 20 and db.list_habits() == []
    assert db.from_iso(task["deadline_at"]) == at(2026, 12, 20)
    assert "повторяется каждый месяц" in reply["text"] and "🔁 каждый месяц, 20 числа" in reply["text"]
    assert "🔁 Не повторять" in buttons(chat.press("task:1"))
    assert "Оплатить интернет 🔁" in chat.say("/list")["text"]


def test_chat_done_from_card_and_undo(chat):
    chat.say("Оплатить интернет каждое 20 число в 12:00")
    reply = chat.press("done:1")
    assert "🔁 Следующий раз: 20 января" in reply["text"]
    assert db.from_iso(open_tasks()[0]["deadline_at"]) == at(2027, 1, 20)
    chat.press("done:1")  # повторное нажатие не создаёт копию
    assert len(open_tasks()) == 1
    chat.press("undo:1")
    assert [t["id"] for t in open_tasks()] == [1]


def test_chat_done_and_undo_on_today_screen(chat):
    chat.say("Оплатить интернет каждое 16 число в 18:00")
    reply = chat.press("t_t:1")
    assert "Следующий раз: 16 января" in reply["text"]
    assert [t["id"] for t in open_tasks()] == [2]
    fix = chat.press("t_fix")
    chat.press(buttons(fix)["↩️ ✅ Оплатить интернет"])
    assert [t["id"] for t in open_tasks()] == [1]


def test_chat_done_via_command(chat):
    chat.say("Оплатить интернет каждое 20 число")
    assert "Следующий раз" in chat.say("/done 1")["text"]


def test_chat_stop_repeating(chat):
    chat.say("Оплатить интернет каждое 20 число")
    reply = chat.press("norepeat:1")
    assert "🔁" not in reply["text"].replace("🔁 Больше не повторяется", "")
    assert "🔁 Не повторять" not in buttons(reply)
    assert db.get_task(1)["repeat_day"] is None
    chat.press("done:1")
    assert open_tasks() == []


def test_chat_rename_and_category_keep_repeat(chat):
    chat.say("Оплатить интернет каждое 20 число")
    chat.press("name:1")
    chat.say("Интернет и ТВ")
    cat = db.find_category("Личное")["id"]
    chat.press(f"setcat:1:{cat}")
    chat.press("done:1")
    copy = open_tasks()[0]
    assert (copy["title"], copy["category"], copy["repeat_day"]) == ("Интернет и ТВ", "Личное", 20)


def test_chat_multiline_schedule_still_creates_habits(chat):
    chat.say("Таджвид каждый день 20:00\nТренировка пн, ср, пт 19:00")
    assert len(db.list_habits()) == 2 and db.list_open_tasks() == []


def test_chat_monthly_without_title(chat):
    assert "не вижу задачу" in chat.say("каждое 5 число")["text"]
    assert db.list_open_tasks() == []
