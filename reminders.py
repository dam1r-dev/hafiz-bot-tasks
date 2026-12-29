"""Ступени напоминаний. Вычисления — чистые функции, отправка — через переданный `send`.

Telegram здесь не используется: `check_and_send` получает асинхронную функцию отправки.
Тексты размечены HTML (<b>), названия задач экранируются.

reminder_stage в БД — сколько ступеней уже обработано (0..8):
  0 — ничего не отправлено, 8 — отправлена ступень «30 минут»,
  OVERDUE_STAGE (9) — отправлено «Просрочено».
"""
import logging
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from html import escape
from typing import Awaitable, Callable

import parsing
from config import TZ

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Stage:
    key: str
    offset: timedelta
    morning: bool  # отправлять в 10:00 дня (дедлайн − offset)


STAGES: tuple[Stage, ...] = (
    Stage("5d", timedelta(days=5), True),
    Stage("3d", timedelta(days=3), True),
    Stage("1d", timedelta(days=1), True),
    Stage("12h", timedelta(hours=12), False),
    Stage("6h", timedelta(hours=6), False),
    Stage("3h", timedelta(hours=3), False),
    Stage("1h", timedelta(hours=1), False),
    Stage("30m", timedelta(minutes=30), False),
)
LAST_STAGE = len(STAGES) - 1          # индекс ступени «30 минут»
ALL_STAGES_DONE = len(STAGES)         # 8
OVERDUE_STAGE = len(STAGES) + 1       # 9

MORNING_TIME = time(10, 0)
QUIET_START = time(23, 0)
QUIET_END = time(7, 0)
REPEAT_LAST_EVERY = timedelta(minutes=30)

DIGEST_FROM = time(9, 0)
DIGEST_UNTIL = time(12, 0)  # если бот включили позже, утренняя сводка уже не нужна
DIGEST_MAX_LINES = 10
TAILS_MAX = 10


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
        if stage < OVERDUE_STAGE:  # один раз; дальше — утренние «Хвосты»
            return Reminder(task.id, overdue_text(task, now), OVERDUE_STAGE)
        return None

    due = [i for i in range(stage, len(STAGES)) if stage_time(deadline, i) <= now]
    if due:
        index = max(due)  # из нескольких прошедших — только самая близкая к дедлайну
        if index != LAST_STAGE and in_quiet_hours(now):
            return None  # бот проспал окно и сейчас ночь — ждём 07:00
        return Reminder(task.id, stage_text(index, task, now), index + 1)

    if stage == ALL_STAGES_DONE and last is not None and now - last >= REPEAT_LAST_EVERY:
        return Reminder(task.id, stage_text(LAST_STAGE, task, now), ALL_STAGES_DONE)
    return None


def stage_text(index: int, task: TaskState, now: datetime) -> str:
    """Срок считается от `now`: если ступень пришла с опозданием, текст всё равно верный."""
    stage = STAGES[index]
    deadline = task.deadline.astimezone(TZ)
    title = f"<b>{escape(task.title)}</b>"
    when = parsing.format_at(deadline, now)

    if stage.morning:
        days = (deadline.date() - now.astimezone(TZ).date()).days
        icon = "⏰" if stage.key == "1d" else "🗓"
        if days <= 1:
            return f"{icon} {title}\nДедлайн {when}"
        return f"{icon} {title}\nДедлайн через {days} {parsing.plural(days, ('день', 'дня', 'дней'))} · {when}"

    icon = {"12h": "⏰", "6h": "❗️", "3h": "❗️"}.get(stage.key, "🚨")
    left = parsing.format_in(deadline - now)
    left = "час" if left == "1 час" else left
    return f"{icon} {title}\nЧерез {left} · {when}"


def overdue_text(task: TaskState, now: datetime) -> str:
    when = parsing.format_at(task.deadline, now)
    return f"‼️ <b>{escape(task.title)}</b>\nПросрочено, дедлайн был {when}"


# ---------- утренняя сводка ----------

def digest_due(now: datetime, last_date: str | None) -> bool:
    """Сводка приходит раз в день, с 9:00 до 12:00."""
    now = now.astimezone(TZ)
    return DIGEST_FROM <= now.time() < DIGEST_UNTIL and last_date != now.date().isoformat()


def digest_text(
    tasks: list[TaskState], now: datetime, today_habits: list[str] | None = None
) -> str | None:
    """Расписание на сегодня, задачи на сегодня и завтра. None — если писать не о чем.

    Просроченное сюда не входит: о нём отдельное сообщение «Хвосты».
    """
    now = now.astimezone(TZ)
    today, tomorrow = [], []
    for task in sorted(tasks, key=lambda t: t.deadline):
        days = (task.deadline.astimezone(TZ).date() - now.date()).days
        if task.deadline <= now:
            continue
        if days == 0:
            today.append(task)
        elif days == 1:
            tomorrow.append(task)
    if not (today or tomorrow or today_habits):
        return None

    blocks = ["☀️ <b>Доброе утро! План на сегодня</b>"]
    if today_habits:
        blocks.append("\n".join(["<b>🔁 Расписание</b>", *today_habits]))
    for header, group in (("📌 Сегодня", today), ("Завтра", tomorrow)):
        if not group:
            continue
        lines = [f"<b>{header}</b>"]
        for t in group[:DIGEST_MAX_LINES]:
            title = escape(parsing.shorten(t.title, 60))
            lines.append(f"• {t.deadline.astimezone(TZ):%H:%M} {title}")
        if len(group) > DIGEST_MAX_LINES:
            lines.append(f"…и ещё {len(group) - DIGEST_MAX_LINES}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


# ---------- хвосты ----------

def overdue_tasks(tasks: list[TaskState], now: datetime) -> list[TaskState]:
    """Невыполненные с прошедшим сроком, самые старые сверху."""
    return sorted((t for t in tasks if t.deadline <= now), key=lambda t: t.deadline)


def tails_text(overdue: list[TaskState], now: datetime) -> str:
    """Утренний разбор несделанного; overdue — непустой результат overdue_tasks."""
    now = now.astimezone(TZ)
    ages = [(now.date() - t.deadline.astimezone(TZ).date()).days for t in overdue]
    question = (
        "Вчера не сделал — почему? Сделай сегодня или перенеси." if 1 in ages
        else "Не сделано вовремя. Сделай сегодня или перенеси."
    )
    lines = []
    for task, days in zip(overdue[:TAILS_MAX], ages):
        line = f"• {escape(parsing.shorten(task.title, 60))} · {parsing.format_when(task.deadline, now)}"
        if days >= 2:
            line += f" · висит {days} {parsing.plural(days, ('день', 'дня', 'дней'))}"
        lines.append(line)
    if len(overdue) > TAILS_MAX:
        lines.append(f"…и ещё {len(overdue) - TAILS_MAX}")
    return "\n".join([f"🧾 <b>Хвосты</b>\n{question}\n", *lines])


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


async def check_and_send(now: datetime, send: Callable[[Reminder], Awaitable[None]]) -> int:
    """Одна проверка: отправляет нужные напоминания, возвращает их число."""
    import db

    sent = 0
    for row in db.tasks_for_reminders():
        reminder = next_reminder(state_from_row(row), now)
        if reminder is None:
            continue
        try:
            await send(reminder)
        except Exception:
            log.exception("Не удалось отправить напоминание по задаче %s", reminder.task_id)
            continue  # состояние не сохраняем — попробуем через минуту
        db.save_reminder_state(reminder.task_id, reminder.new_stage, now)
        sent += 1
    return sent


async def check_digest(
    now: datetime,
    send: Callable[[str], Awaitable[None]],
    send_tails: Callable[[str, list[TaskState]], Awaitable[None]] | None = None,
) -> bool:
    """Отправляет утреннюю сводку и «Хвосты», если пора. Ошибка отправки — повтор через минуту."""
    import db
    import habits

    if not digest_due(now, db.get_meta("last_digest")):
        return False
    tasks = [state_from_row(row) for row in db.tasks_for_reminders()]
    text = digest_text(tasks, now, habits.today_lines(now))
    if text is not None:
        await send(text)
    overdue = overdue_tasks(tasks, now) if send_tails else []
    if overdue:
        await send_tails(tails_text(overdue, now), overdue)
    db.set_meta("last_digest", now.astimezone(TZ).date().isoformat())
    return text is not None or bool(overdue)
