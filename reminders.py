"""Ступени напоминаний. Вычисления — чистые функции, отправка — через переданный `send`.

Telegram здесь не используется: `check_and_send` получает асинхронную функцию отправки.

reminder_stage в БД — сколько ступеней уже обработано (0..8):
  0 — ничего не отправлено, 8 — отправлена ступень «30 минут»,
  OVERDUE_STAGE (9) — отправлено «Просрочено».
"""
import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from typing import Awaitable, Callable

import parsing
from config import TZ

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Stage:
    key: str
    offset: timedelta
    morning: bool  # отправлять в 10:00 дня (дедлайн − offset)
    label: str


STAGES: tuple[Stage, ...] = (
    Stage("5d", timedelta(days=5), True, "5 дней"),
    Stage("3d", timedelta(days=3), True, "3 дня"),
    Stage("1d", timedelta(days=1), True, "1 день"),
    Stage("12h", timedelta(hours=12), False, "12 часов"),
    Stage("6h", timedelta(hours=6), False, "6 часов"),
    Stage("3h", timedelta(hours=3), False, "3 часа"),
    Stage("1h", timedelta(hours=1), False, "1 час"),
    Stage("30m", timedelta(minutes=30), False, "30 минут"),
)
LAST_STAGE = len(STAGES) - 1          # индекс ступени «30 минут»
ALL_STAGES_DONE = len(STAGES)         # 8
OVERDUE_STAGE = len(STAGES) + 1       # 9

MORNING_TIME = time(10, 0)
QUIET_START = time(23, 0)
QUIET_END = time(7, 0)
REPEAT_LAST_EVERY = timedelta(minutes=30)
OVERDUE_EVERY = timedelta(days=1)


@dataclass(frozen=True)
class TaskState:
    id: int
    title: str
    deadline: datetime
    reminder_stage: int
    last_reminder_at: datetime | None


@dataclass(frozen=True)
class Reminder:
    task_id: int
    text: str
    new_stage: int


# ---------- время ступеней ----------

def in_quiet_hours(dt: datetime) -> bool:
    t = dt.astimezone(TZ).time()
    return t >= QUIET_START or t < QUIET_END


def defer_quiet(dt: datetime) -> datetime:
    """Время в тихих часах переносится на ближайшие 07:00."""
    dt = dt.astimezone(TZ)
    if not in_quiet_hours(dt):
        return dt
    day = dt.date() if dt.time() < QUIET_END else dt.date() + timedelta(days=1)
    return datetime.combine(day, QUIET_END, tzinfo=TZ)


def stage_time(deadline: datetime, index: int) -> datetime:
    """Момент отправки ступени с учётом 10:00 и тихих часов."""
    deadline = deadline.astimezone(TZ)
    stage = STAGES[index]
    if stage.morning:
        return datetime.combine((deadline - stage.offset).date(), MORNING_TIME, tzinfo=TZ)
    at = deadline - stage.offset
    return at if index == LAST_STAGE else defer_quiet(at)


def initial_stage(deadline: datetime, now: datetime) -> int:
    """Для новой задачи или нового дедлайна: ступени, чьё время уже прошло, пропускаются."""
    passed = [i for i in range(len(STAGES)) if stage_time(deadline, i) <= now]
    return max(passed) + 1 if passed else 0


# ---------- решение ----------

def next_reminder(task: TaskState, now: datetime) -> Reminder | None:
    """Что отправить по задаче прямо сейчас (или None)."""
    now = now.astimezone(TZ)
    deadline = task.deadline.astimezone(TZ)
    stage = task.reminder_stage
    last = task.last_reminder_at

    if now >= deadline:
        if in_quiet_hours(now):
            return None
        if stage < OVERDUE_STAGE or last is None or now - last >= OVERDUE_EVERY:
            return Reminder(task.id, overdue_text(task.title), OVERDUE_STAGE)
        return None

    due = [i for i in range(stage, len(STAGES)) if stage_time(deadline, i) <= now]
    if due:
        index = max(due)  # из нескольких прошедших — только самая близкая к дедлайну
        if index != LAST_STAGE and in_quiet_hours(now):
            return None  # бот проспал окно и сейчас ночь — ждём 07:00
        return Reminder(task.id, stage_text(index, task, deadline), index + 1)

    if stage == ALL_STAGES_DONE and last is not None and now - last >= REPEAT_LAST_EVERY:
        return Reminder(task.id, stage_text(LAST_STAGE, task, deadline), ALL_STAGES_DONE)
    return None


def stage_text(index: int, task: TaskState, deadline: datetime) -> str:
    stage = STAGES[index]
    title = task.title
    if stage.key in ("5d", "3d"):
        return f"Напоминаю: {title}, дедлайн через {stage.label}, {parsing.format_dt(deadline)}"
    if stage.key in ("1d", "12h"):
        return f"⏰ Осталось {stage.label}: {title}"
    if stage.key in ("6h", "3h"):
        return f"❗❗❗ Через {stage.label} дедлайн: {title}!!!"
    if stage.key == "1h":
        return f"🚨 ЧЕРЕЗ ЧАС: {title.upper()}! Отметить: /done {task.id}"
    return f"🚨🚨 ЧЕРЕЗ 30 МИНУТ: {title.upper()}! Отметить: /done {task.id}"


def overdue_text(title: str) -> str:
    return f"Просрочено: {title}"


# ---------- цикл проверки ----------

def state_from_row(row) -> TaskState:
    from db import from_iso

    return TaskState(
        id=row["id"],
        title=row["title"],
        deadline=from_iso(row["deadline_at"]),
        reminder_stage=row["reminder_stage"],
        last_reminder_at=from_iso(row["last_reminder_at"]),
    )


async def check_and_send(now: datetime, send: Callable[[str], Awaitable[None]]) -> int:
    """Одна проверка: отправляет нужные напоминания, возвращает их число."""
    import db

    sent = 0
    for row in db.tasks_for_reminders():
        reminder = next_reminder(state_from_row(row), now)
        if reminder is None:
            continue
        try:
            await send(reminder.text)
        except Exception:
            log.exception("Не удалось отправить напоминание по задаче %s", reminder.task_id)
            continue  # состояние не сохраняем — попробуем через минуту
        db.save_reminder_state(reminder.task_id, reminder.new_stage, now)
        sent += 1
    return sent
