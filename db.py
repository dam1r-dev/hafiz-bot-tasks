"""Все SQL-запросы. Даты хранятся строками ISO 8601 с поясом Asia/Almaty."""
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime

import config
import parsing
import reminders

DEFAULT_CATEGORIES = ("Учёба", "Проекты", "Работа", "Личное")

SCHEMA = """
CREATE TABLE IF NOT EXISTS categories (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);
CREATE TABLE IF NOT EXISTS tasks (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    title            TEXT NOT NULL,
    category_id      INTEGER NULL REFERENCES categories(id),
    deadline_at      TEXT NULL,
    done_at          TEXT NULL,
    created_at       TEXT NOT NULL,
    reminder_stage   INTEGER NOT NULL DEFAULT 0,
    last_reminder_at TEXT NULL,
    -- Зарезервировано под будущую синхронизацию с Google Calendar.
    gcal_event_id    TEXT NULL,
    -- Раз в месяц: число (1–31), плановое время очередного раза и созданная после выполнения копия.
    repeat_day       INTEGER NULL,
    repeat_from      TEXT NULL,
    next_id          INTEGER NULL
);
-- Повторяющиеся дела. days — цифры дней недели, «024» = пн, ср, пт.
CREATE TABLE IF NOT EXISTS habits (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    title       TEXT NOT NULL,
    days        TEXT NOT NULL DEFAULT '',
    at          TEXT NULL,
    paused      INTEGER NOT NULL DEFAULT 0,
    -- Расписание действует с этого момента: более ранние напоминания не досылаются.
    active_from TEXT NOT NULL,
    -- Счётчик в день (например, истигфар 100 раз); NULL — обычное дело.
    target      INTEGER NULL,
    -- Дело про пост: накануне спрашиваем, в день поста пишем время ифтара.
    fasting     INTEGER NOT NULL DEFAULT 0
);
-- Одна строка на дело и день. status: asked (ждём ответа), done, skipped.
CREATE TABLE IF NOT EXISTS habit_log (
    habit_id INTEGER NOT NULL REFERENCES habits(id),
    day      TEXT NOT NULL,
    status   TEXT NOT NULL,
    asks     INTEGER NOT NULL DEFAULT 0,
    next_at  TEXT NULL,
    count    INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (habit_id, day)
);
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


def to_iso(dt: datetime) -> str:
    return dt.astimezone(config.TZ).isoformat(timespec="seconds")


def from_iso(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value).astimezone(config.TZ) if value else None


@contextmanager
def _connect():
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    """Создаёт таблицы; стандартные категории — только при самом первом запуске."""
    with _connect() as conn:
        conn.executescript(SCHEMA)
        _add_column(conn, "tasks", "repeat_day", "INTEGER NULL")
        _add_column(conn, "tasks", "repeat_from", "TEXT NULL")
        _add_column(conn, "tasks", "next_id", "INTEGER NULL")
        _add_column(conn, "habits", "target", "INTEGER NULL")
        _add_column(conn, "habit_log", "count", "INTEGER NOT NULL DEFAULT 0")
        _add_column(conn, "habits", "fasting", "INTEGER NOT NULL DEFAULT 0")
        _migrate_counters(conn)
        _migrate_fasting(conn)
        _migrate_stages(conn)
        seeded = conn.execute("SELECT 1 FROM meta WHERE key = 'seeded'").fetchone()
        if not seeded:
            conn.executemany(
                "INSERT OR IGNORE INTO categories(name) VALUES (?)",
                [(name,) for name in DEFAULT_CATEGORIES],
            )
            conn.execute("INSERT INTO meta(key, value) VALUES ('seeded', '1')")


def _add_column(conn, table: str, column: str, definition: str) -> None:
    """Миграция живой базы: колонка добавляется, только если её ещё нет."""
    if column not in [r["name"] for r in conn.execute(f"PRAGMA table_info({table})")]:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _migrate_counters(conn) -> None:
    """Один раз: у дел с «100 раз» в названии появляется счётчик."""
    if conn.execute("SELECT 1 FROM meta WHERE key = 'counters_migrated'").fetchone():
        return
    for row in conn.execute("SELECT id, title FROM habits WHERE target IS NULL").fetchall():
        if target := parsing.counter_target(row["title"]):
            conn.execute("UPDATE habits SET target = ? WHERE id = ?", (target, row["id"]))
    conn.execute("INSERT INTO meta(key, value) VALUES ('counters_migrated', '1')")


def _migrate_fasting(conn) -> None:
    """Один раз: дела со словом «пост» в названии помечаются как постные."""
    if conn.execute("SELECT 1 FROM meta WHERE key = 'fasting_migrated'").fetchone():
        return
    for row in conn.execute("SELECT id, title FROM habits").fetchall():
        if parsing.is_fasting(row["title"]):
            conn.execute("UPDATE habits SET fasting = 1 WHERE id = ?", (row["id"],))
    conn.execute("INSERT INTO meta(key, value) VALUES ('fasting_migrated', '1')")


def _migrate_stages(conn) -> None:
    """Один раз: ступеней было восемь, стало три (1 д, 3 ч, 30 мин).

    Новое значение — сколько из оставшихся ступеней (старые номера 2, 5, 7) уже обработано.
    """
    if conn.execute("SELECT 1 FROM meta WHERE key = 'stages_migrated'").fetchone():
        return
    conn.execute(
        "UPDATE tasks SET reminder_stage = CASE WHEN reminder_stage >= 9 THEN ? "
        "ELSE (reminder_stage > 2) + (reminder_stage > 5) + (reminder_stage > 7) END",
        (reminders.OVERDUE_STAGE,),
    )
    conn.execute("INSERT INTO meta(key, value) VALUES ('stages_migrated', '1')")


# ---------- задачи ----------

_TASK_COLUMNS = """
    t.id, t.title, t.category_id, t.deadline_at, t.done_at, t.created_at,
    t.reminder_stage, t.last_reminder_at, t.repeat_day, t.repeat_from, t.next_id,
    c.name AS category
"""


def add_task(title: str, now: datetime) -> int:
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO tasks(title, created_at) VALUES (?, ?)", (title, to_iso(now))
        )
        return cur.lastrowid


def get_task(task_id: int) -> sqlite3.Row | None:
    with _connect() as conn:
        return conn.execute(
            f"SELECT {_TASK_COLUMNS} FROM tasks t "
            "LEFT JOIN categories c ON c.id = t.category_id WHERE t.id = ?",
            (task_id,),
        ).fetchone()


def list_open_tasks() -> list[sqlite3.Row]:
    with _connect() as conn:
        return conn.execute(
            f"SELECT {_TASK_COLUMNS} FROM tasks t "
            "LEFT JOIN categories c ON c.id = t.category_id "
            "WHERE t.done_at IS NULL"
        ).fetchall()


def tasks_done_between(start: datetime, end: datetime) -> list[sqlite3.Row]:
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT {_TASK_COLUMNS} FROM tasks t "
            "LEFT JOIN categories c ON c.id = t.category_id WHERE t.done_at IS NOT NULL"
        ).fetchall()
    return [r for r in rows if start <= from_iso(r["done_at"]) < end]


def tasks_for_reminders() -> list[sqlite3.Row]:
    with _connect() as conn:
        return conn.execute(
            f"SELECT {_TASK_COLUMNS} FROM tasks t "
            "LEFT JOIN categories c ON c.id = t.category_id "
            "WHERE t.done_at IS NULL AND t.deadline_at IS NOT NULL"
        ).fetchall()


def set_done(task_id: int, now: datetime) -> bool:
    """Отмечает задачу; у повторяющейся тут же создаётся следующая — в одной транзакции."""
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE tasks SET done_at = ? WHERE id = ? AND done_at IS NULL",
            (to_iso(now), task_id),
        )
        if cur.rowcount == 0:
            return False
        _spawn_next(conn, task_id, now)
        return True


def _spawn_next(conn, task_id: int, now: datetime) -> None:
    """Копия на следующий месяц: после и планового срока этого раза, и текущего момента."""
    row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if not row["repeat_day"]:
        return
    if row["next_id"] and conn.execute(
        "SELECT 1 FROM tasks WHERE id = ?", (row["next_id"],)
    ).fetchone():
        return  # копия уже есть (возврат в работу не успел её убрать)
    now = now.astimezone(config.TZ)
    planned = from_iso(row["repeat_from"]) or from_iso(row["deadline_at"])
    at = planned.time() if planned else parsing.DEFAULT_TIME
    deadline = parsing.next_monthly(row["repeat_day"], at, max(planned, now) if planned else now)
    new_id = conn.execute(
        "INSERT INTO tasks(title, category_id, deadline_at, created_at, reminder_stage, "
        "repeat_day, repeat_from) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (row["title"], row["category_id"], to_iso(deadline), to_iso(now),
         reminders.initial_stage(deadline, now), row["repeat_day"], to_iso(deadline)),
    ).lastrowid
    conn.execute("UPDATE tasks SET next_id = ? WHERE id = ?", (new_id, task_id))


def reopen_task(task_id: int) -> bool:
    """Возвращает задачу в работу; автоматически созданная копия исчезает, если её не трогали."""
    with _connect() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if row is None:
            return False
        conn.execute("UPDATE tasks SET done_at = NULL WHERE id = ?", (task_id,))
        if row["done_at"] is not None and row["next_id"]:
            _drop_untouched_next(conn, row)
        return True


def _drop_untouched_next(conn, row) -> None:
    nxt = conn.execute("SELECT * FROM tasks WHERE id = ?", (row["next_id"],)).fetchone()
    if nxt is not None:
        untouched = (
            nxt["done_at"] is None and nxt["deadline_at"] == nxt["repeat_from"]
            and nxt["title"] == row["title"] and nxt["category_id"] == row["category_id"]
            and nxt["repeat_day"] == row["repeat_day"]
        )
        if not untouched:
            return  # её уже сделали или поменяли — не трогаем
        conn.execute("DELETE FROM tasks WHERE id = ?", (nxt["id"],))
    conn.execute("UPDATE tasks SET next_id = NULL WHERE id = ?", (row["id"],))


def set_repeat(task_id: int, day: int | None, planned: datetime | None = None) -> None:
    """Повтор раз в месяц; planned — плановый срок этого раза (не меняется при переносе)."""
    with _connect() as conn:
        conn.execute(
            "UPDATE tasks SET repeat_day = ?, repeat_from = ? WHERE id = ?",
            (day, to_iso(planned) if planned else None, task_id),
        )


def rename_task(task_id: int, title: str) -> bool:
    with _connect() as conn:
        cur = conn.execute("UPDATE tasks SET title = ? WHERE id = ?", (title, task_id))
        return cur.rowcount > 0


def set_deadline(task_id: int, deadline: datetime, reminder_stage: int) -> bool:
    """Новый дедлайн сбрасывает историю напоминаний."""
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE tasks SET deadline_at = ?, reminder_stage = ?, last_reminder_at = NULL "
            "WHERE id = ?",
            (to_iso(deadline), reminder_stage, task_id),
        )
        return cur.rowcount > 0


def save_reminder_state(task_id: int, reminder_stage: int, sent_at: datetime) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE tasks SET reminder_stage = ?, last_reminder_at = ? WHERE id = ?",
            (reminder_stage, to_iso(sent_at), task_id),
        )


def delete_task(task_id: int) -> bool:
    with _connect() as conn:
        return conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,)).rowcount > 0


def set_task_category(task_id: int, category_id: int | None) -> bool:
    with _connect() as conn:
        cur = conn.execute(
            "UPDATE tasks SET category_id = ? WHERE id = ?", (category_id, task_id)
        )
        return cur.rowcount > 0


# ---------- служебные значения ----------

def get_meta(key: str) -> str | None:
    with _connect() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else None


def set_meta(key: str, value: str) -> None:
    with _connect() as conn:
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))


def is_quiet() -> bool:
    """Тихий режим: днём бот молчит."""
    return get_meta("quiet") == "1"


# ---------- категории ----------

def list_categories() -> list[sqlite3.Row]:
    with _connect() as conn:
        return conn.execute("SELECT id, name FROM categories ORDER BY name").fetchall()


def find_category(name: str) -> sqlite3.Row | None:
    """Поиск без учёта регистра (SQLite NOCASE не понимает кириллицу)."""
    key = name.strip().casefold()
    return next((c for c in list_categories() if c["name"].casefold() == key), None)


def get_category(category_id: int) -> sqlite3.Row | None:
    return next((c for c in list_categories() if c["id"] == category_id), None)


def add_category(name: str) -> int:
    with _connect() as conn:
        return conn.execute("INSERT INTO categories(name) VALUES (?)", (name,)).lastrowid


def delete_category(category_id: int) -> int:
    """Удаляет категорию, её задачи уходят в «Без категории». Возвращает число задач."""
    with _connect() as conn:
        moved = conn.execute(
            "UPDATE tasks SET category_id = NULL WHERE category_id = ?", (category_id,)
        ).rowcount
        conn.execute("DELETE FROM categories WHERE id = ?", (category_id,))
        return moved


# ---------- расписание ----------

def add_habit(
    title: str, days: str, at: str | None, now: datetime, target: int | None = None
) -> int:
    with _connect() as conn:
        return conn.execute(
            "INSERT INTO habits(title, days, at, active_from, target, fasting) VALUES (?, ?, ?, ?, ?, ?)",
            (title, days, at, to_iso(now), target, int(parsing.is_fasting(title))),
        ).lastrowid


def set_habit_target(habit_id: int, target: int | None) -> None:
    with _connect() as conn:
        conn.execute("UPDATE habits SET target = ? WHERE id = ?", (target, habit_id))


def set_habit_fasting(habit_id: int, fasting: bool) -> None:
    with _connect() as conn:
        conn.execute("UPDATE habits SET fasting = ? WHERE id = ?", (int(fasting), habit_id))


def list_habits() -> list[sqlite3.Row]:
    with _connect() as conn:
        return conn.execute("SELECT * FROM habits ORDER BY at IS NULL, at, id").fetchall()


def get_habit(habit_id: int) -> sqlite3.Row | None:
    with _connect() as conn:
        return conn.execute("SELECT * FROM habits WHERE id = ?", (habit_id,)).fetchone()


def rename_habit(habit_id: int, title: str) -> None:
    with _connect() as conn:
        conn.execute("UPDATE habits SET title = ? WHERE id = ?", (title, habit_id))


def set_habit_schedule(
    habit_id: int, days: str, at: str | None, paused: bool, now: datetime
) -> None:
    """Новое расписание действует с `now`; прежний неотвеченный вопрос снимается."""
    with _connect() as conn:
        conn.execute(
            "UPDATE habits SET days = ?, at = ?, paused = ?, active_from = ? WHERE id = ?",
            (days, at, int(paused), to_iso(now), habit_id),
        )
        conn.execute(
            "DELETE FROM habit_log WHERE habit_id = ? AND day = ? AND status = 'asked'",
            (habit_id, now.astimezone(config.TZ).date().isoformat()),
        )
        conn.execute("UPDATE habit_log SET next_at = NULL WHERE habit_id = ?", (habit_id,))


def delete_habit(habit_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM habit_log WHERE habit_id = ?", (habit_id,))
        conn.execute("DELETE FROM habits WHERE id = ?", (habit_id,))


def habit_log(habit_id: int) -> list[sqlite3.Row]:
    """Отметки от новых к старым."""
    with _connect() as conn:
        return conn.execute(
            "SELECT * FROM habit_log WHERE habit_id = ? ORDER BY day DESC", (habit_id,)
        ).fetchall()


def mark_habit(
    habit_id: int, day: date, status: str, next_at: datetime | None = None,
    count: int | None = None,
) -> None:
    """count=None — счётчик не трогаем."""
    with _connect() as conn:
        conn.execute(
            "INSERT INTO habit_log(habit_id, day, status, next_at, count) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(habit_id, day) DO UPDATE "
            "SET status = excluded.status, next_at = excluded.next_at, "
            "count = CASE WHEN ? THEN excluded.count ELSE count END",
            (habit_id, day.isoformat(), status, to_iso(next_at) if next_at else None,
             count or 0, count is not None),
        )


def set_habit_count(habit_id: int, day: date, count: int) -> None:
    """Только счётчик существующей отметки."""
    with _connect() as conn:
        conn.execute(
            "UPDATE habit_log SET count = ? WHERE habit_id = ? AND day = ?",
            (count, habit_id, day.isoformat()),
        )


def delete_meta(key: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM meta WHERE key = ?", (key,))


def unmark_habit(habit_id: int, day: date) -> None:
    with _connect() as conn:
        conn.execute(
            "DELETE FROM habit_log WHERE habit_id = ? AND day = ?", (habit_id, day.isoformat())
        )


def save_habit_ask(habit_id: int, day: date, next_at: datetime | None) -> None:
    """Вопрос отправлен. Ответ, который успел прийти во время отправки, не затирается."""
    with _connect() as conn:
        conn.execute(
            "INSERT INTO habit_log(habit_id, day, status, asks, next_at) "
            "VALUES (?, ?, 'asked', 1, ?) "
            "ON CONFLICT(habit_id, day) DO UPDATE "
            "SET asks = asks + 1, next_at = excluded.next_at WHERE status = 'asked'",
            (habit_id, day.isoformat(), to_iso(next_at) if next_at else None),
        )
