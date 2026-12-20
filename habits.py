"""Расписание: повторяющиеся дела по дням недели. Telegram здесь не используется.

В назначенное время приходит «Пора», затем, если ответа нет, вопрос «Уже сделано?»
через час и ещё через час. Любой ответ прекращает напоминания до следующего раза.
"""
import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from html import escape
from typing import Awaitable, Callable

import db
import parsing
from config import TZ
from reminders import in_quiet_hours

log = logging.getLogger(__name__)

ASK_AGAIN = timedelta(hours=1)
MAX_ASKS = 3
LATE = timedelta(minutes=30)

MARKS = {"done": "✅", "skipped": "⏭", "asked": "⬜️", None: "⬜️"}


@dataclass(frozen=True)
class Habit:
    id: int
    title: str
    days: tuple[int, ...]
    at: time | None
    paused: bool
    active_from: datetime

    @property
    def ready(self) -> bool:
        return bool(self.days) and self.at is not None

    def on(self, day: date) -> datetime:
        return datetime.combine(day, self.at, tzinfo=TZ)


@dataclass(frozen=True)
class Mark:
    status: str
    asks: int
    next_at: datetime | None


@dataclass(frozen=True)
class Ask:
    habit_id: int
    day: date
    text: str


# ---------- решение ----------

def next_ask(habit: Habit, marks: dict[date, Mark], now: datetime) -> Ask | None:
    """Что спросить прямо сейчас (или None)."""
    if not habit.ready or habit.paused:
        return None
    now = now.astimezone(TZ)
    # Вчерашний день нужен, если «через час» пришлось на время после полуночи.
    for day in (now.date(), now.date() - timedelta(days=1)):
        mark = marks.get(day)
        if mark is None:
            moment = habit.on(day)
            if day.weekday() not in habit.days or moment < habit.active_from:
                continue
        elif mark.status == "asked" and mark.next_at is not None:
            moment = mark.next_at
        else:
            continue
        if moment > now:
            continue
        # Бот был выключен: ночью и на следующий день опоздавшее не досылаем.
        if now - moment > LATE and (in_quiet_hours(now) or day != now.date()):
            continue
        return Ask(habit.id, day, ask_text(habit, mark.asks if mark else 0))
    return None


def ask_text(habit: Habit, asks: int) -> str:
    title = escape(habit.title)
    return f"❓ <b>{title}</b>\nУже сделано?" if asks else f"🔔 Пора: <b>{title}</b>"


def ask_again_at(asks: int, now: datetime) -> datetime | None:
    """Когда повторить, если не ответят. asks — сколько раз уже спросили. Ночью не повторяем."""
    again = now + ASK_AGAIN
    return None if asks >= MAX_ASKS or in_quiet_hours(again) else again


def next_time(habit: Habit, today_status: str | None, now: datetime) -> datetime | None:
    if not habit.ready or habit.paused:
        return None
    now = now.astimezone(TZ)
    for ahead in range(8):
        day = now.date() + timedelta(days=ahead)
        if ahead == 0 and today_status in ("done", "skipped"):
            continue
        if day.weekday() in habit.days and habit.on(day) > now:
            return habit.on(day)
    return None


def streak(marks: dict[date, Mark], today: date) -> int:
    """Сколько раз подряд сделано. Пропуск по кнопке серию не прерывает, молчание — прерывает."""
    count = 0
    for day in sorted(marks, reverse=True):
        status = marks[day].status
        if status == "done":
            count += 1
        elif status == "asked" and day < today:
            break
    return count


# ---------- чтение из базы ----------

def from_row(row) -> Habit:
    return Habit(
        id=row["id"],
        title=row["title"],
        days=tuple(int(d) for d in row["days"]),
        at=time.fromisoformat(row["at"]) if row["at"] else None,
        paused=bool(row["paused"]),
        active_from=db.from_iso(row["active_from"]),
    )


def get(habit_id: int) -> Habit | None:
    row = db.get_habit(habit_id)
    return from_row(row) if row else None


def all_habits() -> list[Habit]:
    return [from_row(row) for row in db.list_habits()]


def marks_of(habit_id: int) -> dict[date, Mark]:
    return {
        date.fromisoformat(r["day"]): Mark(r["status"], r["asks"], db.from_iso(r["next_at"]))
        for r in db.habit_log(habit_id)
    }


def save_schedule(
    habit: Habit, now: datetime, *, days=None, at: time | None = None, paused: bool | None = None
) -> None:
    days = habit.days if days is None else tuple(sorted(days))
    at = at or habit.at
    paused = habit.paused if paused is None else paused
    db.set_habit_schedule(
        habit.id, "".join(map(str, days)), f"{at:%H:%M}" if at else None, paused, now
    )


def today_lines(now: datetime) -> list[str]:
    """Дела на сегодня с отметками, по времени."""
    today = now.astimezone(TZ).date()
    lines = []
    for habit in all_habits():
        if not habit.ready or habit.paused or today.weekday() not in habit.days:
            continue
        mark = marks_of(habit.id).get(today)
        title = escape(parsing.shorten(habit.title, 60))
        lines.append(f"{MARKS[mark.status if mark else None]} {habit.at:%H:%M} — {title}")
    return lines


# ---------- цикл проверки ----------

async def check_and_send(now: datetime, send: Callable[[Ask], Awaitable[None]]) -> int:
    sent = 0
    for habit in all_habits():
        marks = marks_of(habit.id)
        ask = next_ask(habit, marks, now)
        if ask is None:
            continue
        try:
            await send(ask)
        except Exception:
            log.exception("Не удалось отправить напоминание по расписанию %s", habit.id)
            continue  # попробуем через минуту
        asks = (marks[ask.day].asks if ask.day in marks else 0) + 1
        db.save_habit_ask(habit.id, ask.day, ask_again_at(asks, now))
        sent += 1
    return sent
