"""Пост и ифтар: распознавание, вечерний вопрос накануне, время ифтара."""
import asyncio
import sqlite3
from datetime import date, datetime, timedelta

import pytest

import bot
import config
import db
import habits
import keyboards as kb
import parsing
from tests.test_backup import OLD_SCHEMA
from tests.test_bot import NOW, buttons, chat  # noqa: F401  (chat — фикстура)

THU = date(2026, 12, 17)


def at(day, hour, minute=0):
    return datetime(2026, 12, day, hour, minute, tzinfo=config.TZ)


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "t.db"))
    db.init_db()


def iftar(day=THU) -> str:
    return f"{habits.iftar_at(day):%H:%M}"


# ---------- распознавание ----------

@pytest.mark.parametrize("title, fasting", [
    ("Пост в пн и чт", True), ("Пост", True), ("ПОСТ по понедельникам", True),
    ("Поставить будильник", False), ("Посты читать", False), ("Пост в инстаграм", False),
    ("Написать пост в телеграм", False), ("Пост в блоге", False), ("Пост в LinkedIn", False),
])
def test_is_fasting(title, fasting):
    assert parsing.is_fasting(title) is fasting


def test_fasting_set_on_creation(base):
    db.add_habit("Пост", "03", "05:00", NOW)
    db.add_habit("Поставить будильник", "0123456", "22:00", NOW)
    assert [h.fasting for h in habits.all_habits()] == [True, False]


def test_chat_creates_fasting_habit(chat):  # noqa: F811
    chat.say("Пост в пн и чт 5:00")
    habit = habits.get(1)
    assert habit.fasting and habit.days == (0, 3)


def test_migration_of_old_database(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SCHEMA)
    for title in ("Пост в пн и чт", "Поставить будильник", "Пост в инстаграм", "Таджвид"):
        conn.execute("INSERT INTO habits(title, days, at, active_from) VALUES (?, '03', '05:00', "
                     "'2026-01-01T10:00:00+05:00')", (title,))
    conn.execute("INSERT INTO habit_log(habit_id, day, status) VALUES (1, '2026-12-14', 'done')")
    conn.commit()
    conn.close()
    monkeypatch.setattr(config, "DB_PATH", str(path))
    db.init_db()
    assert [h.fasting for h in habits.all_habits()] == [True, False, False, False]
    assert habits.marks_of(1)[date(2026, 12, 14)].status == "done"  # данные целы
    db.set_habit_fasting(1, False)
    db.init_db()  # повторный запуск не перезаписывает выбор
    assert habits.get(1).fasting is False


# ---------- вечер накануне ----------

def eve(moment):
    out = []

    async def send(day, text):
        out.append((day, text))

    asyncio.run(habits.check_fasting_eve(moment, send))
    return out


def test_eve_window_and_text(base):
    db.add_habit("Пост", "3", "05:00", at(1, 12))
    assert eve(at(16, 19, 59)) == []
    assert eve(at(16, 21)) == []
    [(day, text)] = eve(at(16, 20))
    assert day == THU
    assert text == f"🌙 Завтра пост (чт)\nНамерение и сухур. Ифтар примерно в {iftar()}."
    assert eve(at(16, 20, 1)) == [] and eve(at(16, 20, 59)) == []  # один раз на день
    assert db.get_meta("last_fast_eve") == "2026-12-17"


def test_eve_only_on_fasting_days_and_active(base):
    db.add_habit("Пост", "3", "05:00", at(1, 12))
    db.add_habit("Таджвид", "0123456", "20:00", at(1, 12))
    assert eve(at(15, 20)) == [] and eve(at(17, 20)) == []  # завтра не четверг
    assert len(eve(at(16, 20))) == 1  # про Таджвид молчим


def test_eve_not_for_paused_or_unfinished_or_marked(base):
    db.add_habit("Пост", "3", "05:00", at(1, 12))
    habits.save_schedule(habits.get(1), at(1, 12), paused=True)
    assert eve(at(16, 20)) == []
    habits.save_schedule(habits.get(1), at(1, 12), paused=False)
    db.mark_habit(1, THU, "skipped")
    assert eve(at(16, 20)) == []
    db.unmark_habit(1, THU)
    db.mark_habit(1, THU, "done")
    assert eve(at(16, 20)) == []
    db.add_habit("Пост без времени", "3", None, at(1, 12))
    assert eve(at(16, 20)) == []


def test_eve_retry_after_failure(base):
    db.add_habit("Пост", "3", "05:00", at(1, 12))

    async def broken(day, text):
        raise RuntimeError("нет сети")

    assert not asyncio.run(habits.check_fasting_eve(at(16, 20), broken))
    assert db.get_meta("last_fast_eve") is None
    assert len(eve(at(16, 20, 1))) == 1


def test_eve_two_habits_one_message(base):
    db.add_habit("Пост", "3", "05:00", at(1, 12))
    db.add_habit("Пост ещё", "3", "05:30", at(1, 12))
    assert len(eve(at(16, 20))) == 1


# ---------- кнопки вечернего вопроса ----------

def test_yes_does_not_mark_anything(chat):  # noqa: F811
    db.add_habit("Пост", "3", "05:00", NOW)
    reply = chat.press(f"f_yes:{THU.toordinal()}")
    assert reply["text"] == f"🌙 Завтра пост. Да примет Аллах! Ифтар примерно в {iftar()}."
    assert habits.marks_of(1) == {}


def test_skip_then_undo_still_reminds(chat):  # noqa: F811
    db.add_habit("Пост", "3", "05:00", NOW)
    ordinal = THU.toordinal()
    reply = chat.press(f"f_no:{ordinal}")
    assert "пропускаем" in reply["text"] and habits.marks_of(1)[THU].status == "skipped"
    assert buttons(reply)["↩️ Отменить"] == f"f_undo:{ordinal}"
    asked = []

    async def send(ask):
        asked.append(ask.text)

    asyncio.run(habits.check_and_send(at(17, 5), send))
    assert asked == []  # пропуск — не спрашиваем
    reply = chat.press(f"f_undo:{ordinal}")
    assert reply["text"].startswith("🌙 Завтра пост (чт)")
    assert set(buttons(reply)) == {"✅ Буду", "⏭ Не в этот раз"}
    assert habits.marks_of(1) == {}
    asyncio.run(habits.check_and_send(at(17, 5), send))
    assert "Пора" in asked[0]


def test_skip_twice_and_deleted_habit_alert(chat):  # noqa: F811
    db.add_habit("Пост", "3", "05:00", NOW)
    chat.press(f"f_no:{THU.toordinal()}")
    chat.press(f"f_no:{THU.toordinal()}")
    assert chat.alert()
    assert habits.marks_of(1)[THU].status == "skipped"


def test_eve_and_iftar_through_reminder_job(chat, monkeypatch):  # noqa: F811
    db.add_habit("Пост", "3", "05:00", NOW)

    class Context:
        bot = chat.app.bot

    def run(moment):
        monkeypatch.setattr(bot, "now", lambda: moment)
        chat.telegram.calls.clear()
        chat.loop.run_until_complete(bot.reminder_job(Context))
        return [p for name, p in chat.telegram.calls if name == "sendMessage"]

    [message] = run(at(16, 20))
    assert "Завтра пост" in message["text"]
    assert set(buttons(message)) == {"✅ Буду", "⏭ Не в этот раз"}
    assert run(at(16, 20, 1)) == []
    texts = [m["text"] for m in run(habits.iftar_at(THU))]  # рядом может быть и обычный вопрос
    assert sum("Время ифтара" in t and iftar() in t for t in texts) == 1


# ---------- ифтар ----------

def iftar_ticks(moment):
    out = []

    async def send(text):
        out.append(text)

    asyncio.run(habits.check_iftar(moment, send))
    return out


def test_iftar_window_and_once(base):
    db.add_habit("Пост", "3", "05:00", at(1, 12))
    start = habits.iftar_at(THU)
    assert iftar_ticks(start - timedelta(minutes=1)) == []
    assert iftar_ticks(at(16, 20)) == []  # не четверг
    assert iftar_ticks(start) == [f"🍽 Время ифтара (примерно {iftar()}). Приятного аппетита!"]
    assert iftar_ticks(start + timedelta(minutes=1)) == []


def test_iftar_dropped_when_late(base):
    db.add_habit("Пост", "3", "05:00", at(1, 12))
    start = habits.iftar_at(THU)
    assert iftar_ticks(start + timedelta(minutes=20)) == []
    assert len(iftar_ticks(start + timedelta(minutes=19))) == 1


@pytest.mark.parametrize("status, sent", [("skipped", 0), ("missed", 0), ("done", 1), ("asked", 1)])
def test_iftar_depends_on_mark(base, status, sent):
    db.add_habit("Пост", "3", "05:00", at(1, 12))
    db.mark_habit(1, THU, status)
    assert len(iftar_ticks(habits.iftar_at(THU))) == sent


def test_iftar_not_for_regular_or_paused(base):
    db.add_habit("Таджвид", "3", "05:00", at(1, 12))
    db.add_habit("Пост", "3", "05:00", at(1, 12))
    habits.save_schedule(habits.get(2), at(1, 12), paused=True)
    assert iftar_ticks(habits.iftar_at(THU)) == []


def test_iftar_retry_and_single_message(base):
    db.add_habit("Пост", "3", "05:00", at(1, 12))
    db.add_habit("Пост ещё", "3", "05:30", at(1, 12))
    start = habits.iftar_at(THU)

    async def broken(text):
        raise RuntimeError("нет сети")

    assert not asyncio.run(habits.check_iftar(start, broken))
    assert db.get_meta("last_iftar") is None
    assert len(iftar_ticks(start + timedelta(minutes=1))) == 1


def test_failed_fasting_send_does_not_block_reminder_job(chat, monkeypatch):  # noqa: F811
    db.add_habit("Пост", "3", "05:00", NOW)
    db.add_task("Отчёт", NOW)
    db.set_deadline(1, at(16, 18), 0)
    monkeypatch.setattr(bot, "now", lambda: at(16, 20))

    class Context:
        bot = chat.app.bot

    chat.telegram.fail = {"sendMessage"}
    chat.loop.run_until_complete(bot.reminder_job(Context))  # не падает
    assert db.get_meta("last_fast_eve") is None


# ---------- где показывается ифтар ----------

def test_iftar_in_today_digest_and_card(chat):  # noqa: F811
    db.add_habit("Пост", "0123456", "05:00", NOW)
    db.add_habit("Таджвид", "0123456", "20:00", NOW)
    note = f" · ифтар ≈{iftar(NOW.date())}"
    text = chat.say(kb.MENU_TODAY)["text"]
    assert f"05:00 Пост{note}" in text and "Таджвид ·" not in text
    assert any(line.endswith(note) for line in habits.today_lines(NOW))
    assert f"🌙 Ифтар сегодня ≈{iftar(NOW.date())}" in chat.press("habit:1")["text"]
    assert "Ифтар сегодня" not in chat.press("habit:2")["text"]
    db.mark_habit(1, NOW.date(), "skipped")
    assert "ифтар" not in chat.say(kb.MENU_TODAY)["text"]
    assert "Ифтар сегодня" not in chat.press("habit:1")["text"]
    db.mark_habit(1, NOW.date(), "done")
    assert note in chat.say(kb.MENU_TODAY)["text"]


def test_iftar_in_digest(base):
    import reminders

    db.add_habit("Пост", "0123456", "05:00", at(1, 12))
    text = reminders.digest_text([], at(16, 9), habits.today_lines(at(16, 9)))
    assert f"ифтар ≈{iftar(date(2026, 12, 16))}" in text


def test_fasting_toggle_button_only_with_word(chat):  # noqa: F811
    chat.say("Пост в пн и чт 5:00")
    chat.say("Поставить будильник каждый день 22:00")
    assert buttons(chat.press("habit:1"))["🌙 Пост: вкл"] == "h_fast:1"
    assert not any("Пост:" in label for label in buttons(chat.press("habit:2")))
    reply = chat.press("h_fast:1")
    assert "🌙 Пост: выкл" in buttons(reply) and not habits.get(1).fasting
    reply = chat.press("h_fast:1")
    assert "🌙 Пост: вкл" in buttons(reply) and habits.get(1).fasting


def test_instagram_post_can_be_enabled_by_hand(chat):  # noqa: F811
    chat.say("Пост в инстаграм каждый день 12:00")
    assert not habits.get(1).fasting
    assert buttons(chat.press("habit:1"))["🌙 Пост: выкл"] == "h_fast:1"
    chat.press("h_fast:1")
    assert habits.get(1).fasting


def test_markers_survive_restore():
    import backup

    assert {"last_fast_eve", "last_iftar", "last_monthly"} <= set(backup.KEEP_META)


def test_iftar_has_margin():
    """Не раньше заката: 21 декабря 16:20 по расчёту, 16:23 с запасом."""
    assert f"{habits.iftar_at(date(2026, 12, 21)):%H:%M}" == "16:23"
