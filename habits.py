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

MARKS = {"done": "✅", "skipped": "⏭", "missed": "❌"}
CLOSED = tuple(MARKS)  # день отмечен, больше не спрашиваем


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
        if ahead == 0 and today_status in CLOSED:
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
        elif status == "missed" or (status == "asked" and day < today):
            break
    return count


# ---------- статистика ----------
# Считается по отметкам: «сделано» — да, вопрос без ответа за прошедший день — нет.
# «Не сегодня» и дни, когда бот был выключен, в план не входят.

REPORT_FROM = time(9, 0)
REPORT_UNTIL = time(12, 0)


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def tally(marks: dict[date, Mark], start: date, end: date, today: date) -> tuple[int, int]:
    """(сделано, из скольких) за дни start..end включительно."""
    done = missed = 0
    for day, mark in marks.items():
        if start <= day <= end:
            done += mark.status == "done"
            missed += mark.status == "missed" or (mark.status == "asked" and day < today)
    return done, done + missed


def score(done: int, planned: int) -> str:
    if not planned:
        return "—"
    share = done / planned
    icon = "🏆" if share == 1 else "🟢" if share >= 0.7 else "🟡" if share >= 0.4 else "🔴"
    return f"{icon} {done}/{planned}"


def percent(done: int, planned: int) -> str:
    return f"{round(100 * done / planned)}%" if planned else "—"


def stats_text(now: datetime) -> str | None:
    """Экран «Статистика»: эта неделя, прошлая, 30 дней."""
    today = now.astimezone(TZ).date()
    this_week = week_start(today)
    last_week = this_week - timedelta(days=7)
    rows, total = [], [0, 0]
    for habit in all_habits():
        marks = marks_of(habit.id)
        now_w = tally(marks, this_week, today, today)
        prev_w = tally(marks, last_week, this_week - timedelta(days=1), today)
        month = tally(marks, today - timedelta(days=29), today, today)
        if not (now_w[1] or prev_w[1] or month[1]):
            continue
        total = [total[0] + month[0], total[1] + month[1]]
        line = f"<b>{escape(parsing.shorten(habit.title, 40))}</b>\n      {score(*now_w)} · {score(*prev_w)} · {percent(*month)}"
        if days := streak(marks, today):
            line += f" · 🔥 {days}"
        rows.append(line)
    if not rows:
        return None
    return "\n\n".join([
        "📊 <b>Статистика</b>\n<i>эта неделя · прошлая · 30 дней</i>",
        "\n".join(rows),
        f"За 30 дней сделано {percent(*total)}",
    ])


@dataclass(frozen=True)
class DayStat:
    day: date
    done: int
    planned: int | None   # None — день ещё впереди
    missed: tuple[str, ...]


def week_days(start: date, now: datetime) -> list[DayStat]:
    """Неделя с `start` по дням. Сегодня в план входит и то, что ещё не отмечено."""
    today = now.astimezone(TZ).date()
    items = [(habit, marks_of(habit.id)) for habit in all_habits()]
    result = []
    for offset in range(7):
        day = start + timedelta(days=offset)
        if day > today:
            result.append(DayStat(day, 0, None, ()))
            continue
        done, planned, missed = 0, 0, []
        for habit, marks in items:
            status = marks[day].status if day in marks else None
            if status == "done":
                done += 1
                planned += 1
            elif status == "missed" or (status == "asked" and day < today):
                planned += 1
                missed.append(habit.title)
            elif day == today and status in (None, "asked") and habit.ready \
                    and not habit.paused and day.weekday() in habit.days:
                planned += 1  # сегодня ещё не отмечено — пока не промах
        result.append(DayStat(day, done, planned, tuple(missed)))
    return result


def days_text(days: list[DayStat]) -> str:
    lines = []
    for d in days:
        if not d.planned:
            continue  # день впереди или дел не было — на графике это разрыв линии
        name = f"{parsing.weekday_name(d.day)} {d.day.day:02}.{d.day.month:02}"
        if d.done == d.planned:
            lines.append(f"{name} · {d.done}/{d.planned} ✅")
        else:
            line = f"{name} · {d.done}/{d.planned}"
            if d.missed:
                line += " · нет: " + ", ".join(escape(parsing.shorten(t, 25)) for t in d.missed)
            lines.append(line)
    return "\n".join(lines)


def week_chart(start: date, now: datetime) -> tuple[bytes, str]:
    """Картинка недели и подпись по дням."""
    import chart

    days = week_days(start, now)
    points = [
        chart.Point(parsing.weekday_name(d.day), f"{d.day.day:02}.{d.day.month:02}", d.done, d.planned)
        for d in days
    ]
    end = start + timedelta(days=6)
    image = chart.render_week(
        points, f"Неделя {parsing.format_range(start, end)}", "дела по расписанию · сделано за день"
    )
    return image, days_text(days)


def weekly_report(now: datetime) -> str | None:
    """Итоги прошлой недели, пн–вс. None — если отмечать было нечего."""
    today = now.astimezone(TZ).date()
    end = week_start(today) - timedelta(days=1)
    start = end - timedelta(days=6)
    rows, total, best = [], [0, 0], (0, "")
    for habit in all_habits():
        marks = marks_of(habit.id)
        done, planned = tally(marks, start, end, today)
        if not planned:
            continue
        total = [total[0] + done, total[1] + planned]
        rows.append((done / planned, f"{score(done, planned)} {escape(parsing.shorten(habit.title, 40))}"))
        best = max(best, (streak(marks, today), habit.title))
    if not rows:
        return None
    share = total[0] / total[1]
    verdict = (
        "Идеальная неделя, машаАллах!" if share == 1 else
        "Отличная неделя!" if share >= 0.8 else
        "Хорошо, есть куда расти." if share >= 0.5 else
        "Неделя была тяжёлой. Новая — новый шанс."
    )
    lines = [line for _, line in sorted(rows, key=lambda r: -r[0])]
    blocks = [
        f"📊 <b>Итоги недели</b> · {start.day}.{start.month:02}–{end.day}.{end.month:02}",
        "\n".join(lines),
        f"Всего: {total[0]} из {total[1]} ({percent(*total)})\n{verdict}",
    ]
    if best[0] > 1:
        blocks.append(f"🔥 Лучшая серия: {escape(best[1])}, {best[0]} подряд")
    blocks.append("<b>По дням</b>\n" + days_text(week_days(start, now)))
    return "\n\n".join(blocks)


async def check_weekly(
    now: datetime, send: Callable[[str, bytes], Awaitable[None]]
) -> bool:
    """В понедельник утром, раз в неделю: текст и график. Ошибка отправки — повтор через минуту."""
    now = now.astimezone(TZ)
    monday = week_start(now.date()).isoformat()
    if not (REPORT_FROM <= now.time() < REPORT_UNTIL) or db.get_meta("last_weekly") == monday:
        return False
    text = weekly_report(now)
    if text is not None:
        image, _ = week_chart(week_start(now.date()) - timedelta(days=7), now)
        await send(text, image)
    db.set_meta("last_weekly", monday)
    return text is not None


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
        line = f"{habit.at:%H:%M} {escape(parsing.shorten(habit.title, 60))}"
        status = mark.status if mark else None
        lines.append(f"{MARKS[status]} <s>{line}</s>" if status in CLOSED else f"• {line}")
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
