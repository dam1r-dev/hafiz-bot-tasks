"""Данные для картинки дня: из базы — в простой список для chart.render_day."""
from datetime import datetime, time, timedelta

import chart
import db
import habits
import reminders
from config import TZ


def day_plan(day_habits, open_tasks, done_tasks, now: datetime) -> list[chart.DayItem]:
    """Чистая функция.

    day_habits — [(Habit, Mark | None)] на сегодня, open_tasks — [TaskState] со сроком,
    done_tasks — [(название, срок)] выполненных.
    """
    now = now.astimezone(TZ)
    today = now.date()
    items = []
    iftar = False
    for habit, mark in day_habits:
        status = mark.status if mark else None
        iftar = iftar or bool(habits.fast_note(habit, status, today))
        if status not in habits.CLOSED:
            status = "late" if habit.on(today) <= now else "open"
        count = min(mark.count, habit.target) if mark and habit.target else 0
        items.append(chart.DayItem(
            "habit", habit.at, habit.title, status, f"{count}/{habit.target}" if count else ""))
    for task in open_tasks:
        deadline = task.deadline.astimezone(TZ)
        if deadline.date() == today:
            items.append(chart.DayItem("task", deadline.time(), task.title))
    for title, deadline in done_tasks:
        if deadline is not None and deadline.astimezone(TZ).date() == today:
            items.append(chart.DayItem("task", deadline.astimezone(TZ).time(), title, "done"))
    for task in reminders.overdue_tasks(open_tasks, now):
        if task.deadline.astimezone(TZ).date() < today:  # сегодняшние и так стоят на шкале
            items.append(chart.DayItem("tail", None, task.title))
    if iftar:
        items.append(chart.DayItem("iftar", habits.iftar_at(today).time(), ""))
    return items


def collect(now: datetime) -> list[chart.DayItem]:
    now = now.astimezone(TZ)
    start = datetime.combine(now.date(), time(0), tzinfo=TZ)
    done = db.tasks_done_between(datetime(2000, 1, 1, tzinfo=TZ), start + timedelta(days=1))
    return day_plan(
        habits.day_items(now.date()),
        [reminders.state_from_row(row) for row in db.tasks_for_reminders()],
        [(row["title"], db.from_iso(row["deadline_at"])) for row in done],
        now,
    )


def image(now: datetime) -> bytes:
    return chart.render_day(collect(now), now.astimezone(TZ))
