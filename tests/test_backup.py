import asyncio
import os
import sqlite3
from datetime import datetime

import pytest

import backup
import bot
import config
import db
from tests.test_bot import NOW, OWNER, buttons, chat  # noqa: F401  (chat — фикстура)

SUNDAY = datetime(2026, 12, 20, 21, 30, tzinfo=config.TZ)

# База первой версии: без target, count и колонок повторов.
OLD_SCHEMA = """
CREATE TABLE categories (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE);
CREATE TABLE tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL,
    category_id INTEGER NULL REFERENCES categories(id), deadline_at TEXT NULL,
    done_at TEXT NULL, created_at TEXT NOT NULL, reminder_stage INTEGER NOT NULL DEFAULT 0,
    last_reminder_at TEXT NULL, gcal_event_id TEXT NULL);
CREATE TABLE habits (
    id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, days TEXT NOT NULL DEFAULT '',
    at TEXT NULL, paused INTEGER NOT NULL DEFAULT 0, active_from TEXT NOT NULL);
CREATE TABLE habit_log (
    habit_id INTEGER NOT NULL REFERENCES habits(id), day TEXT NOT NULL, status TEXT NOT NULL,
    asks INTEGER NOT NULL DEFAULT 0, next_at TEXT NULL, PRIMARY KEY (habit_id, day));
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
"""


def old_db_bytes(tmp_path, name="old.db") -> bytes:
    path = tmp_path / name
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SCHEMA)
    conn.execute("INSERT INTO tasks(title, created_at) VALUES ('Старая задача', '2026-01-01T10:00:00+06:00')")
    conn.execute("INSERT INTO habits(title, days, at, active_from) VALUES "
                 "('Зарядка', '0123456', '07:00', '2026-01-01T10:00:00+06:00')")
    conn.commit()
    conn.close()
    return path.read_bytes()


def make_copy(tmp_path, monkeypatch, titles=("Из копии 1", "Из копии 2"), meta=()) -> bytes:
    """Готовая копия: отдельная база с двумя задачами и одним делом."""
    with monkeypatch.context() as m:
        m.setattr(config, "DB_PATH", str(tmp_path / "other.db"))
        db.init_db()
        for title in titles:
            db.add_task(title, NOW)
        db.add_habit("Из копии: дело", "0123456", "20:00", NOW)
        for key, value in meta:
            db.set_meta(key, value)
        data = backup.snapshot()
    os.remove(tmp_path / "other.db")
    return data


@pytest.fixture
def base(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "t.db"))
    db.init_db()


def tables_of(data: bytes, tmp_path) -> set[str]:
    path = tmp_path / "peek.db"
    path.write_bytes(data)
    conn = sqlite3.connect(path)
    try:
        return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    finally:
        conn.close()


# ---------- снимок и проверка ----------

def test_snapshot_roundtrip(base, tmp_path, monkeypatch):
    db.add_task("Отчёт", NOW)
    db.add_habit("Зарядка", "0123456", "07:00", NOW)
    data = backup.snapshot()
    assert "tasks" in tables_of(data, tmp_path)
    os.remove(config.DB_PATH)  # соединения закрыты, файл не занят (важно для Windows)
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "new.db"))
    db.init_db()
    assert backup.restore(data) == backup.Summary(tasks=1, habits=1)
    assert [t["title"] for t in db.list_open_tasks()] == ["Отчёт"]
    assert [h["title"] for h in db.list_habits()] == ["Зарядка"]


def test_filename():
    assert backup.filename(SUNDAY.date()) == "hafiz-2026-12-20.db"


def test_validate_ok_and_old_schema(base, tmp_path):
    assert backup.validate(backup.snapshot()) == backup.Summary(0, 0)
    assert backup.validate(old_db_bytes(tmp_path)) == backup.Summary(1, 1)


def corrupt(tmp_path) -> bytes:
    return (backup.snapshot()[:100] + b"\xff" * 4000)


@pytest.mark.parametrize("kind", ["text", "empty", "no_tables", "wrong_table", "trigger", "view",
                                  "missing_column", "truncated", "too_large"])
def test_validate_rejects(base, tmp_path, kind):
    path = tmp_path / "bad.db"
    if kind == "text":
        data = "это не база".encode()
    elif kind == "empty":
        data = b""
    elif kind == "too_large":
        data = b"SQLite format 3\x00" + b"\0" * backup.MAX_SIZE
    elif kind == "truncated":
        data = corrupt(tmp_path)
    else:
        conn = sqlite3.connect(path)
        conn.executescript(OLD_SCHEMA)
        if kind == "no_tables":
            conn.executescript("DROP TABLE habit_log")
        elif kind == "wrong_table":
            conn.executescript("DROP TABLE tasks; CREATE TABLE foo (x)")
        elif kind == "trigger":
            conn.executescript(
                "CREATE TRIGGER t AFTER INSERT ON tasks BEGIN DELETE FROM meta; END")
        elif kind == "view":
            conn.executescript("CREATE VIEW v AS SELECT * FROM tasks")
        else:
            conn.executescript("DROP TABLE meta; CREATE TABLE meta (key TEXT PRIMARY KEY)")
        conn.commit()
        conn.close()
        data = path.read_bytes()
    with pytest.raises(backup.InvalidBackup) as error:
        backup.validate(data)
    reasons = {"trigger": "triggers", "view": "triggers", "wrong_table": "no table tasks",
               "no_tables": "no table habit_log", "missing_column": "lacks columns"}
    if kind in reasons:
        assert reasons[kind] in str(error.value)


def test_failed_restore_keeps_live_db(base, tmp_path):
    db.add_task("Живая", NOW)
    with pytest.raises(backup.InvalidBackup):
        backup.restore(b"garbage")
    assert [t["title"] for t in db.list_open_tasks()] == ["Живая"]


# ---------- еженедельная копия ----------

@pytest.mark.parametrize("moment, last, due", [
    (datetime(2026, 12, 20, 21, 0, tzinfo=config.TZ), None, True),
    (datetime(2026, 12, 20, 21, 59, tzinfo=config.TZ), None, True),
    (datetime(2026, 12, 20, 20, 59, tzinfo=config.TZ), None, False),
    (datetime(2026, 12, 20, 22, 0, tzinfo=config.TZ), None, False),
    (datetime(2026, 12, 19, 21, 30, tzinfo=config.TZ), None, False),  # суббота
    (datetime(2026, 12, 20, 21, 30, tzinfo=config.TZ), "2026-12-20", False),
    (datetime(2026, 12, 20, 21, 30, tzinfo=config.TZ), "2026-12-13", True),
])
def test_backup_due(moment, last, due):
    assert backup.backup_due(moment, last) is due


def run(coro):
    return asyncio.run(coro)


def test_weekly_once(base):
    sent = []

    async def send(data, name):
        sent.append((data, name))

    assert run(backup.check_and_send(SUNDAY, send)) is True
    assert run(backup.check_and_send(SUNDAY, send)) is False
    assert [name for _, name in sent] == ["hafiz-2026-12-20.db"]
    assert db.get_meta("last_backup") == "2026-12-20"


def test_weekly_retry_after_failure(base):
    attempts = []

    async def broken(data, name):
        attempts.append(name)
        raise RuntimeError("нет сети")

    assert run(backup.check_and_send(SUNDAY, broken)) is False
    assert db.get_meta("last_backup") is None  # дату запоминаем только после успеха

    async def fine(data, name):
        attempts.append(name)

    assert run(backup.check_and_send(SUNDAY, fine)) is True
    assert len(attempts) == 2 and db.get_meta("last_backup") == "2026-12-20"


def run_job(chat, monkeypatch, moment):
    monkeypatch.setattr(bot, "now", lambda: moment)

    class Context:
        bot = chat.app.bot

    chat.telegram.calls.clear()
    chat.loop.run_until_complete(bot.reminder_job(Context))


def test_job_sends_silent_document_and_survives_failure(chat, monkeypatch):
    chat.say("Отчёт 20.12 22:30")
    chat.telegram.fail.add("sendDocument")
    run_job(chat, monkeypatch, SUNDAY.replace(minute=45))
    assert db.get_meta("last_backup") is None  # копия не ушла, но задание не упало
    chat.telegram.fail.clear()
    run_job(chat, monkeypatch, SUNDAY.replace(minute=46))
    name, content, params = chat.telegram.documents[0]
    assert name == "hafiz-2026-12-20.db" and params["disable_notification"] is True
    assert params["caption"] == "💾 Резервная копия. Чтобы восстановить: /restore"
    assert backup.validate(content).tasks == 1
    run_job(chat, monkeypatch, SUNDAY.replace(minute=47))
    assert "sendDocument" not in [n for n, _ in chat.telegram.calls]  # уже отправлено


def test_job_failure_does_not_block_other_jobs(chat, monkeypatch):
    chat.say("Отчёт 20.12 22:15")  # напоминание «30 минут» наступает в 21:45
    chat.telegram.fail.add("sendDocument")
    run_job(chat, monkeypatch, SUNDAY.replace(minute=45))
    assert "sendMessage" in [n for n, _ in chat.telegram.calls]


# ---------- /backup и /restore в чате ----------

def test_backup_command(chat):
    chat.say("Отчёт завтра")
    chat.say("/backup")
    name, content, params = chat.telegram.documents[0]
    assert name == "hafiz-2026-12-16.db" and params["caption"].startswith("💾 Резервная копия")
    assert backup.validate(content).tasks == 1


def test_restore_confirm(chat, tmp_path, monkeypatch):
    chat.say("Старая задача завтра")
    db.set_meta("last_digest", "2026-12-16")
    db.set_meta("msg:task:1", "55")
    copy = make_copy(tmp_path, monkeypatch, meta=[
        ("last_digest", "2026-01-01"), ("last_backup", "2026-01-04"), ("msg:task:9", "7"),
        ("grp:3", "{}"), ("avatar", "old"), ("last_weekly", "2026-01-05")])
    assert chat.say("/restore")["text"] == "Пришли файл копии (.db). Текущие данные заменятся."
    reply = chat.send_file(copy, "hafiz-2026-12-13.db")
    assert "Копия от 13 декабря: задач 2, дел в расписании 1. Заменить текущие данные?" in reply["text"]
    assert buttons(reply) == {"✅ Заменить": "rs_yes", "⬅️ Отмена": "rs_no"}
    assert [t["title"] for t in db.list_open_tasks()] == ["Старая задача"]  # пока ничего не менялось

    reply = chat.press("rs_yes")
    assert reply["text"] == "✅ Восстановил: задач 2, дел 1"
    name, content, params = chat.telegram.documents[0]
    assert params["caption"] == "💾 Данные до восстановления"
    assert backup.validate(content).tasks == 1  # в копии — прежние данные
    assert sorted(t["title"] for t in db.list_open_tasks()) == ["Из копии 1", "Из копии 2"]
    # метки доставки из копии убраны, суточные метки остались живыми
    assert db.get_meta("msg:task:9") is None and db.get_meta("grp:3") is None
    assert db.get_meta("msg:task:1") is None
    assert db.get_meta("last_digest") == "2026-12-16"
    assert db.get_meta("last_backup") is None and db.get_meta("avatar") is None
    assert db.get_meta("last_weekly") is None


def test_restore_cancel(chat, tmp_path, monkeypatch):
    chat.say("Старая задача завтра")
    copy = make_copy(tmp_path, monkeypatch)
    chat.say("/restore")
    chat.send_file(copy)
    assert "Отменено" in chat.press("rs_no")["text"]
    chat.press("rs_yes")
    assert "Нечего заменять" in chat.alert()
    assert [t["title"] for t in db.list_open_tasks()] == ["Старая задача"]


def test_restore_yes_with_nothing_waiting(chat):
    chat.press("rs_yes")
    assert "/restore" in chat.alert()


def test_other_action_drops_waiting_copy(chat, tmp_path, monkeypatch):
    copy = make_copy(tmp_path, monkeypatch)
    chat.say("/restore")
    chat.send_file(copy)
    chat.press("list")
    chat.press("rs_yes")
    assert "Нечего заменять" in chat.alert() and db.list_open_tasks() == []
    chat.say("/restore")
    chat.send_file(copy)
    chat.say("Купить молоко завтра")  # текст вместо ответа: копия сброшена, задача создана
    chat.press("rs_yes")
    assert "Нечего заменять" in chat.alert()
    assert [t["title"] for t in db.list_open_tasks()] == ["Купить молоко"]


def test_restore_aborts_if_pre_restore_copy_fails(chat, tmp_path, monkeypatch):
    chat.say("Старая задача завтра")
    copy = make_copy(tmp_path, monkeypatch)
    chat.say("/restore")
    chat.send_file(copy)
    chat.telegram.fail.add("sendDocument")
    reply = chat.press("rs_yes")
    assert "ничего не менял" in reply["text"]
    assert [t["title"] for t in db.list_open_tasks()] == ["Старая задача"]


def test_document_without_restore(chat, tmp_path, monkeypatch):
    copy = make_copy(tmp_path, monkeypatch)
    assert "сначала отправь /restore" in chat.send_file(copy)["text"]
    assert db.list_open_tasks() == []
    reply = chat.send_file(copy, caption="/restore")  # подпись заменяет команду
    assert "Заменить текущие данные?" in reply["text"]


def test_invalid_file_keeps_waiting(chat, tmp_path, monkeypatch):
    chat.say("/restore")
    assert chat.send_file(b"hello")["text"] == "Это не копия базы Хафиза, ничего не менял."
    reply = chat.send_file(make_copy(tmp_path, monkeypatch))  # можно прислать другой файл
    assert "Заменить текущие данные?" in reply["text"]


def test_too_large_file_is_not_downloaded(chat):
    chat.say("/restore")
    reply = chat.send_file(b"x", size=backup.MAX_SIZE + 1)
    assert "20 МБ" in reply["text"]
    assert "getFile" not in [n for n, _ in chat.telegram.calls]


def test_old_backup_is_migrated(chat, tmp_path):
    chat.say("/restore")
    reply = chat.send_file(old_db_bytes(tmp_path))
    assert "задач 1, дел в расписании 1" in reply["text"]
    assert chat.press("rs_yes")["text"] == "✅ Восстановил: задач 1, дел 1"
    task = db.list_open_tasks()[0]
    assert task["title"] == "Старая задача" and task["repeat_day"] is None
    assert db.list_habits()[0]["target"] is None
    chat.say("/list")  # и с новой базой всё работает


def test_stranger_cannot_use_backup(chat, tmp_path, monkeypatch):
    copy = make_copy(tmp_path, monkeypatch)
    assert chat.say("/backup", chat_id=7) is None and chat.telegram.documents == []
    assert chat.say("/restore", chat_id=7) is None
    assert chat.send_file(copy, caption="/restore", chat_id=7) is None
    assert chat.press("rs_yes", chat_id=7) is None
    assert db.list_open_tasks() == []
