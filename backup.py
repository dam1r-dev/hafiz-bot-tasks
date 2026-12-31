"""Копия базы: снимок, проверка чужого файла и восстановление. Telegram здесь не используется."""
import logging
import sqlite3
import tempfile
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Awaitable, Callable

import config
import db

log = logging.getLogger(__name__)

MAX_SIZE = 20 * 1024 * 1024  # лимит скачивания файла ботом в Telegram
CAPTION = "💾 Резервная копия. Чтобы восстановить: /restore"
BEFORE_CAPTION = "💾 Данные до восстановления"
BACKUP_FROM = time(21, 0)
BACKUP_UNTIL = time(22, 0)
SUNDAY = 6
_HEADER = b"SQLite format 3\x00"

# Минимум колонок, на которые опирается код. Новее (target, count, repeat_*) добавит init_db.
REQUIRED = {
    "tasks": {"id", "title", "category_id", "deadline_at", "done_at", "created_at",
              "reminder_stage", "last_reminder_at"},
    "categories": {"id", "name"},
    "meta": {"key", "value"},
    "habits": {"id", "title", "days", "at", "paused", "active_from"},
    "habit_log": {"habit_id", "day", "status", "asks", "next_at"},
}
# Состояние «уже отправлено сегодня» принадлежит живой базе: после восстановления не слать заново.
KEEP_META = (
    "last_digest", "last_weekly", "last_monthly", "last_evening", "last_backup", "avatar",
    "last_fast_eve", "last_iftar", "quiet",
)
# Ссылки на сообщения Telegram из чужой базы бессмысленны.
DROP_META_LIKE = ("msg:%", "grp:%")


class InvalidBackup(Exception):
    pass


@dataclass(frozen=True)
class Summary:
    tasks: int   # открытые задачи
    habits: int  # дела в расписании


def filename(day: date) -> str:
    return f"hafiz-{day.isoformat()}.db"


def snapshot() -> bytes:
    """Согласованная копия живой базы через online backup API."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        path = Path(folder) / "snapshot.db"
        src = sqlite3.connect(config.DB_PATH)
        dst = sqlite3.connect(path)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        return path.read_bytes()


# ---------- проверка чужого файла ----------

def _open_readonly(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
    conn.execute("PRAGMA trusted_schema = OFF")
    return conn


def _inspect(path: Path) -> Summary:
    conn = _open_readonly(path)
    try:
        if conn.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise InvalidBackup("integrity_check")
        objects = conn.execute("SELECT type, name, sql FROM sqlite_master").fetchall()
        if any(kind in ("trigger", "view") for kind, _, _ in objects):
            raise InvalidBackup("triggers or views")
        if any(kind == "table" and "VIRTUAL" in (sql or "").upper() for kind, _, sql in objects):
            raise InvalidBackup("virtual table")
        tables = {name for kind, name, _ in objects if kind == "table"}
        for table, columns in REQUIRED.items():
            if table not in tables:
                raise InvalidBackup(f"no table {table}")
            have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
            if not columns <= have:
                raise InvalidBackup(f"table {table} lacks columns")
        return Summary(
            conn.execute("SELECT COUNT(*) FROM tasks WHERE done_at IS NULL").fetchone()[0],
            conn.execute("SELECT COUNT(*) FROM habits").fetchone()[0],
        )
    finally:
        conn.close()


def validate(data: bytes) -> Summary:
    """Проверяет присланный файл на временной копии. Не годится — InvalidBackup."""
    if len(data) > MAX_SIZE:
        raise InvalidBackup("too large")
    if not data.startswith(_HEADER):
        raise InvalidBackup("not sqlite")
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        path = Path(folder) / "check.db"
        path.write_bytes(data)
        try:
            return _inspect(path)
        except sqlite3.Error as error:
            raise InvalidBackup(str(error)) from error


# ---------- восстановление ----------

def _prepare(path: Path) -> None:
    """В копии: убирает ссылки на чужие сообщения, возвращает метки живой базы."""
    live = {k: db.get_meta(k) for k in KEEP_META}
    live_seq = int(db.get_meta("grp_seq") or 0)
    conn = sqlite3.connect(path)
    try:
        for pattern in DROP_META_LIKE:
            conn.execute("DELETE FROM meta WHERE key LIKE ?", (pattern,))
        for key, value in live.items():
            if value is None:
                conn.execute("DELETE FROM meta WHERE key = ?", (key,))
            else:
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)", (key, value))
        # Номера общих вопросов не должны повторяться: старые кнопки в чате ссылаются на них.
        row = conn.execute("SELECT value FROM meta WHERE key = 'grp_seq'").fetchone()
        seq = max(live_seq, int(row[0]) if row and str(row[0]).isdigit() else 0)
        if seq:
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('grp_seq', ?)", (str(seq),))
        conn.commit()
    finally:
        conn.close()


def restore(data: bytes) -> Summary:
    """Заменяет живую базу проверенной копией одной операцией backup API, затем мигрирует."""
    summary = validate(data)
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        path = Path(folder) / "restore.db"
        path.write_bytes(data)
        _prepare(path)
        src = sqlite3.connect(path)
        dst = sqlite3.connect(config.DB_PATH)
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
    db.init_db()
    return summary


# ---------- еженедельная копия ----------

def backup_due(now: datetime, last: str | None) -> bool:
    """Воскресенье, 21:00–21:59, раз в день."""
    now = now.astimezone(config.TZ)
    return (
        now.weekday() == SUNDAY and BACKUP_FROM <= now.time() < BACKUP_UNTIL
        and last != now.date().isoformat()
    )


async def check_and_send(
    now: datetime, send: Callable[[bytes, str], Awaitable[None]]
) -> bool:
    """Отправляет копию, если пора. Дату запоминает после успеха; ошибка — повтор через минуту."""
    if not backup_due(now, db.get_meta("last_backup")):
        return False
    day = now.astimezone(config.TZ).date()
    try:
        await send(snapshot(), filename(day))
    except Exception:
        log.exception("Не удалось отправить резервную копию")
        return False
    db.set_meta("last_backup", day.isoformat())
    return True
