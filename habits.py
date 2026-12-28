"""Расписание: повторяющиеся дела по дням недели. Telegram здесь не используется.

В назначенное время приходит «Пора», затем, если ответа нет, вопрос «Уже сделано?»
через час и ещё через час. Любой ответ прекращает напоминания до следующего раза.
"""
import calendar
import json
import logging
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from html import escape
from typing import Awaitable, Callable

import db
import parsing
import sun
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
    target: int | None = None  # счётчик в день: «Истигфар 100 раз»
    fasting: bool = False      # дело про пост: накануне вопрос, на закате — ифтар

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
    count: int = 0


@dataclass(frozen=True)
class Ask:
    habit_id: int
    day: date
    text: str
    group: int = 0                  # id общего сообщения; 0 — одно дело
    members: tuple[int, ...] = ()   # дела общего сообщения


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
        return Ask(habit.id, day, ask_text(habit, mark.asks if mark else 0, mark.count if mark else 0))
    return None


def ask_text(habit: Habit, asks: int, count: int = 0) -> str:
    title = escape(habit.title)
    text = f"❓ <b>{title}</b>\nУже сделано?" if asks else f"🔔 Пора: <b>{title}</b>"
    return text + (f"\n🔢 {count}/{habit.target}" if habit.target else "")


def progress(habit: Habit, mark: Mark | None, always: bool = False) -> str:
    """« · 47/100» для дел со счётчиком; при нуле молчит, если не always."""
    count = mark.count if mark else 0
    return f" · {count}/{habit.target}" if habit.target and (count or always) else ""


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


@dataclass(frozen=True)
class Compare:
    previous: list[DayStat]   # прошлая неделя; дни вне сравнения — planned None
    delta: int                # разница долей в п.п. (по округлённым процентам)


def _share(days: list[DayStat]) -> tuple[int, int]:
    return (sum(d.done for d in days if d.planned), sum(d.planned for d in days if d.planned))


def week_compare(start: date, days: list[DayStat], now: datetime) -> Compare | None:
    """Сравнение с прошлой неделей. Идущая неделя — только те же дни, что уже закончились."""
    current = now.astimezone(TZ)
    today = current.date()
    if start + timedelta(days=6) < today:
        count = 7
    else:
        count = (today - start).days + (current.time() >= EVENING_FROM)
    if count <= 0:
        return None
    previous = week_days(start - timedelta(days=7), now)
    now_done, now_planned = _share(days[:count])
    old_done, old_planned = _share(previous[:count])
    if not (now_planned and old_planned):
        return None
    delta = round(100 * now_done / now_planned) - round(100 * old_done / old_planned)
    shown = [d if i < count else DayStat(d.day, 0, None, ()) for i, d in enumerate(previous)]
    return Compare(shown, delta)


def delta_text(delta: int, tail: str) -> str:
    """«📈 +12 п.п. к прошлой неделе»; tail — «к прошлой неделе»."""
    if delta == 0:
        return "➡️ как на прошлой неделе"
    return f"{'📈 +' if delta > 0 else '📉 −'}{abs(delta)} п.п. {tail}"


def week_chart(start: date, now: datetime) -> tuple[bytes, str]:
    """Картинка недели и подпись по дням."""
    import chart

    def points(days):
        return [chart.Point(parsing.weekday_name(d.day), f"{d.day.day:02}.{d.day.month:02}",
                            d.done, d.planned) for d in days]

    days = week_days(start, now)
    compare = week_compare(start, days, now)
    end = start + timedelta(days=6)
    image = chart.render_week(
        points(days), f"Неделя {parsing.format_range(start, end)}",
        "дела по расписанию · сделано за день",
        points(compare.previous) if compare else None, compare.delta if compare else None,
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
    days = week_days(start, now)
    summary = f"Всего: {total[0]} из {total[1]} ({percent(*total)})\n{verdict}"
    if compare := week_compare(start, days, now):
        summary += "\n" + delta_text(compare.delta, "к прошлой неделе")
    blocks = [
        f"📊 <b>Итоги недели</b> · {start.day}.{start.month:02}–{end.day}.{end.month:02}",
        "\n".join(lines),
        summary,
    ]
    if best[0] > 1:
        blocks.append(f"🔥 Лучшая серия: {escape(best[1])}, {best[0]} подряд")
    blocks.append("<b>По дням</b>\n" + days_text(days))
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
        try:
            await send(text, image)
        except Exception:  # остальные напоминания из-за отчёта не задерживаем
            log.exception("Не удалось отправить итоги недели")
            return False
    db.set_meta("last_weekly", monday)
    return text is not None


# ---------- итоги месяца ----------

MONTHLY_DAYS = 3  # если бот был выключен 1-го, отчёт придёт 2-го или 3-го


def month_range(year: int, month: int) -> tuple[date, date]:
    return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])


def month_weeks(first: date, last: date) -> list[tuple[date, date]]:
    """Недели пн–вс внутри месяца; первая и последняя могут быть неполными."""
    weeks, start = [], first
    while start <= last:
        end = min(week_start(start) + timedelta(days=6), last)
        weeks.append((start, end))
        start = end + timedelta(days=1)
    return weeks


def prev_month(year: int, month: int) -> tuple[int, int]:
    return (year - 1, 12) if month == 1 else (year, month - 1)


def _range_label(start: date, end: date) -> str:
    return str(start.day) if start == end else f"{start.day}–{end.day}"


def _total(items, start: date, end: date, today: date) -> tuple[int, int]:
    done = planned = 0
    for _, marks in items:
        d, p = tally(marks, start, end, today)
        done, planned = done + d, planned + p
    return done, planned


def month_caption(year: int, month: int, now: datetime, items=None) -> tuple[str, int, int] | None:
    """Подпись к графику месяца и (сделано, из скольких). None — отмечать было нечего."""
    today = now.astimezone(TZ).date()
    first, last = month_range(year, month)
    if first > today:
        return None
    end = min(last, today)
    items = items if items is not None else [(h, marks_of(h.id)) for h in all_habits()]
    rows = []  # (доля, запланировано, название, сделано)
    total = [0, 0]
    for habit, marks in items:
        done, planned = tally(marks, first, end, today)
        if planned:
            total = [total[0] + done, total[1] + planned]
            rows.append((done / planned, planned, habit.title, done))
    if not total[1]:
        return None
    head = f"📊 <b>Итоги месяца</b> · {parsing.month_name(month)}"
    if end < last:
        head += f" (по {end.day}.{end.month:02})"
    lines = [f"Всего: {total[0]} из {total[1]} ({percent(*total)})"]
    eligible = [r for r in rows if r[1] >= 3]
    if len(eligible) >= 2:
        best = max(eligible, key=lambda r: (round(100 * r[0]), r[1]))
        weak = min(eligible, key=lambda r: (round(100 * r[0]), -r[1]))
        if round(100 * best[0]) != round(100 * weak[0]):
            for icon, text, r in (("🏆", "Лучше всего", best), ("🌱", "Подтянуть", weak)):
                lines.append(f"{icon} {text}: {escape(parsing.shorten(r[2], 30))}, "
                             f"{r[3]} из {r[1]} ({percent(r[3], r[1])})")
    tasks = len(db.tasks_done_between(
        datetime.combine(first, time(0), tzinfo=TZ),
        datetime.combine(end + timedelta(days=1), time(0), tzinfo=TZ)))
    if tasks:
        lines.append(f"✅ Задач закрыто: {tasks}")
    prev_year, prev_m = prev_month(year, month)
    old_first, old_last = month_range(prev_year, prev_m)
    old = _total(items, old_first, old_last, today)
    if old[1]:
        delta = round(100 * total[0] / total[1]) - round(100 * old[0] / old[1])
        name = parsing.month_name(prev_m, "dat")
        lines.append("➡️ без изменений к " + name if delta == 0 else
                     f"{'📈 +' if delta > 0 else '📉 −'}{abs(delta)} п.п. к {name}")
    return head + "\n\n" + "\n".join(lines), total[0], total[1]


def month_chart(year: int, month: int, now: datetime) -> tuple[bytes, str] | None:
    """Картинка месяца (точка на неделю) и подпись. None — данных за месяц нет."""
    import chart

    today = now.astimezone(TZ).date()
    items = [(h, marks_of(h.id)) for h in all_habits()]
    caption = month_caption(year, month, now, items)
    if caption is None:
        return None
    first, last = month_range(year, month)
    points = []
    for start, end in month_weeks(first, last):
        if start > today:
            points.append(chart.Point(_range_label(start, end), "", 0, None))
        else:
            done, planned = _total(items, start, min(end, today), today)
            points.append(chart.Point(_range_label(start, end), "", done, planned))
    image = chart.render_month(
        points, f"{parsing.month_name(month).capitalize()} {year}",
        "дела по расписанию · сделано по неделям",
    )
    return image, caption[0]


async def check_monthly(
    now: datetime, send: Callable[[str, bytes], Awaitable[None]]
) -> bool:
    """1–3 числа утром, раз в месяц: итоги прошлого месяца. Ошибка отправки — повтор через минуту."""
    now = now.astimezone(TZ)
    year, month = prev_month(now.year, now.month)
    key = f"{year}-{month:02}"
    if not (REPORT_FROM <= now.time() < REPORT_UNTIL) or now.day > MONTHLY_DAYS \
            or db.get_meta("last_monthly") == key:
        return False
    report = month_chart(year, month, now)
    if report is not None:
        try:
            await send(report[1], report[0])
        except Exception:
            log.exception("Не удалось отправить итоги месяца")
            return False
    db.set_meta("last_monthly", key)
    return report is not None


# ---------- пост и ифтар ----------

EVE_FROM = time(20, 0)
EVE_UNTIL = time(21, 0)
IFTAR_WINDOW = timedelta(minutes=20)
IFTAR_MARGIN = timedelta(minutes=3)  # запас к расчётному закату: раньше времени объявлять нельзя


def iftar_at(day: date) -> datetime:
    """Закат с запасом, округлённый вверх до минуты: раньше ифтар не объявляем."""
    moment = sun.sunset(day) + IFTAR_MARGIN
    floor = moment.replace(second=0, microsecond=0)
    return floor if floor == moment else floor + timedelta(minutes=1)


def fast_note(habit: Habit, status: str | None, day: date) -> str:
    """« · ифтар ≈16:26» у постного дела, которое не пропущено и не провалено."""
    if not habit.fasting or status in ("skipped", "missed"):
        return ""
    return f" · ифтар ≈{iftar_at(day):%H:%M}"


def fasting_on(day: date) -> list[tuple[Habit, Mark | None]]:
    """Постные дела, стоящие в расписании на этот день."""
    return [(h, m) for h, m in day_items(day) if h.fasting]


def fast_eve_text(day: date) -> str:
    return (f"🌙 Завтра пост ({parsing.weekday_name(day).lower()})\n"
            f"Намерение и сухур. Ифтар примерно в {iftar_at(day):%H:%M}.")


def fast_yes_text(day: date) -> str:
    return f"🌙 Завтра пост. Да примет Аллах! Ифтар примерно в {iftar_at(day):%H:%M}."


def iftar_text(day: date) -> str:
    return f"🍽 Время ифтара (примерно {iftar_at(day):%H:%M}). Приятного аппетита!"


def fast_skip(day: date) -> int:
    """«Не в этот раз»: отмечает пропуск у постных дел дня. Возвращает, у скольких."""
    count = 0
    for habit, mark in fasting_on(day):
        if mark is None or mark.status == "asked":
            db.mark_habit(habit.id, day, "skipped")
            count += 1
    return count


def fast_unskip(day: date, now: datetime) -> int:
    count = 0
    for habit, mark in fasting_on(day):
        if mark is not None and mark.status == "skipped":
            undo(habit, day, now)  # время дела ещё впереди — напоминание придёт как обычно
            count += 1
    return count


async def check_fasting_eve(
    now: datetime, send: Callable[[date, str], Awaitable[None]]
) -> bool:
    """Вечером перед постным днём (20:00–20:59), раз на день. Ошибка отправки — повтор через минуту."""
    now = now.astimezone(TZ)
    target = now.date() + timedelta(days=1)
    if not (EVE_FROM <= now.time() < EVE_UNTIL) or db.get_meta("last_fast_eve") == target.isoformat():
        return False
    if not any(m is None or m.status not in CLOSED for _, m in fasting_on(target)):
        return False
    try:
        await send(target, fast_eve_text(target))
    except Exception:
        log.exception("Не удалось отправить вопрос про пост")
        return False
    db.set_meta("last_fast_eve", target.isoformat())
    return True


async def check_iftar(now: datetime, send: Callable[[str], Awaitable[None]]) -> bool:
    """С заката и 20 минут после, раз в день. Опоздали — не шлём."""
    now = now.astimezone(TZ)
    day = now.date()
    start = iftar_at(day)
    if not (start <= now < start + IFTAR_WINDOW) or db.get_meta("last_iftar") == day.isoformat():
        return False
    if not any(m is None or m.status not in ("skipped", "missed") for _, m in fasting_on(day)):
        return False
    try:
        await send(iftar_text(day))
    except Exception:
        log.exception("Не удалось отправить время ифтара")
        return False
    db.set_meta("last_iftar", day.isoformat())
    return True


# ---------- чтение из базы ----------

def from_row(row) -> Habit:
    return Habit(
        id=row["id"],
        title=row["title"],
        days=tuple(int(d) for d in row["days"]),
        at=time.fromisoformat(row["at"]) if row["at"] else None,
        paused=bool(row["paused"]),
        active_from=db.from_iso(row["active_from"]),
        target=row["target"],
        fasting=bool(row["fasting"]),
    )


def get(habit_id: int) -> Habit | None:
    row = db.get_habit(habit_id)
    return from_row(row) if row else None


def all_habits() -> list[Habit]:
    return [from_row(row) for row in db.list_habits()]


def marks_of(habit_id: int) -> dict[date, Mark]:
    return {
        date.fromisoformat(r["day"]): Mark(r["status"], r["asks"], db.from_iso(r["next_at"]), r["count"])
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
        line = f"{habit.at:%H:%M} {escape(parsing.shorten(habit.title, 60))}{progress(habit, mark)}"
        status = mark.status if mark else None
        note = fast_note(habit, status, today)
        lines.append(f"{MARKS[status]} <s>{line}</s>{note}" if status in CLOSED else f"• {line}{note}")
    return lines


# ---------- отметки и счётчик ----------

def mark_done(habit: Habit, day: date) -> None:
    """Сделано; у счётчика заодно добирается цель."""
    mark = marks_of(habit.id).get(day)
    count = habit.target or None
    db.mark_habit(habit.id, day, "done", count=count)


def undo(habit: Habit, day: date, now: datetime) -> None:
    """Снять отметку: счётчик обнуляется. Время ещё не пришло — напоминание придёт как обычно."""
    if habit.ready and habit.on(day) > now:
        db.unmark_habit(habit.id, day)
    else:
        db.mark_habit(habit.id, day, "asked", count=0)


def add_count(habit: Habit, day: date, amount: int, now: datetime) -> Mark:
    """+N к счётчику дня. Дошли до цели — дело сделано.

    Сверх нормы не считаем: счёт упирается в цель, после отметки не растёт.
    """
    mark = marks_of(habit.id).get(day)
    if habit.target and mark is not None and mark.status == "done":
        return mark
    count = (mark.count if mark else 0) + amount
    if habit.target and count >= habit.target:
        db.mark_habit(habit.id, day, "done", count=habit.target)
    elif mark is not None:
        db.set_habit_count(habit.id, day, count)  # статус и повтор вопроса не трогаем
    else:
        # Строка «asked» без next_at значит «не спрашивать»: до своего времени оставляем напоминание.
        first = habit.on(day) if habit.ready and habit.on(day) > now else None
        db.mark_habit(habit.id, day, "asked", first, count=count)
    return marks_of(habit.id)[day]


# ---------- вечерний итог ----------

EVENING_FROM = time(22, 0)
EVENING_UNTIL = time(23, 0)


@dataclass(frozen=True)
class Evening:
    day: date
    text: str
    items: tuple[tuple[int, str], ...]  # (id, название) ещё не отмеченного


def day_items(day: date) -> list[tuple[Habit, Mark | None]]:
    """Дела расписания на день, по времени."""
    return [
        (habit, marks_of(habit.id).get(day)) for habit in all_habits()
        if habit.ready and not habit.paused and day.weekday() in habit.days
    ]


def evening_view(day: date) -> Evening:
    """Итог дня: что ещё не отмечено. Считается заново при каждой отметке."""
    items = day_items(day)
    done = sum(1 for _, m in items if m and m.status == "done")
    left = [
        (h, m) for h, m in items
        if (m is None or m.status == "asked") and h.on(day) >= h.active_from
    ]
    text = "🌙 <b>Итог дня</b>\n"
    if left:
        lines = [f"• {h.at:%H:%M} {escape(parsing.shorten(h.title, 50))}{progress(h, m)}" for h, m in left]
        text += f"Сделано {done} из {len(items)}. Осталось отметить:\n" + "\n".join(lines)
    else:
        text += f"Сделано {done} из {len(items)}" + (", машаАллах! 🎉" if done == len(items) else "")
    return Evening(day, text, tuple((h.id, h.title) for h, _ in left))


def stop_repeats(day: date, ids: set[int], now: datetime) -> None:
    """Вечерний итог заменяет повторы «Уже сделано?»; первое напоминание, что ещё впереди, остаётся."""
    for habit, mark in day_items(day):
        if habit.id not in ids:
            continue
        if mark is None:
            if habit.on(day) <= now:
                db.save_habit_ask(habit.id, day, None)
        elif mark.status == "asked":
            first = mark.asks == 0 and mark.next_at is not None and mark.next_at > now
            if not first:
                db.mark_habit(habit.id, day, "asked", None)


async def check_evening(now: datetime, send: Callable[[Evening], Awaitable[None]]) -> bool:
    """Раз в день с 22:00 до 23:00. Нечего отмечать — молчим. Ошибка отправки — повтор через минуту."""
    now = now.astimezone(TZ)
    day = now.date()
    if not (EVENING_FROM <= now.time() < EVENING_UNTIL) or db.get_meta("last_evening") == day.isoformat():
        return False
    view = evening_view(day)
    if view.items:
        try:
            await send(view)
        except Exception:  # остальные напоминания из-за итога не задерживаем
            log.exception("Не удалось отправить итог дня")
            return False
        stop_repeats(day, {i for i, _ in view.items}, now)
    db.set_meta("last_evening", day.isoformat())
    return bool(view.items)


# ---------- общее сообщение ----------
# Состав группы лежит в meta («grp:<id>»): в callback_data на него места нет.

GROUP_KEEP = 50
HEADINGS = {"ask": "🔔 <b>Пора</b>", "fri": "🕌 <b>Пятница</b>", "rep": "❓ <b>Уже сделано?</b>"}


@dataclass(frozen=True)
class GroupView:
    group: int
    day: date
    text: str
    items: tuple[tuple[int, str], ...]  # (id, название) ещё не отмеченного


def make_group(habit_list: list[Habit], day: date, repeat: bool) -> int:
    """Записывает состав группы; старые записи стираются, чтобы meta не росла."""
    gid = int(db.get_meta("grp_seq") or 0) + 1
    db.set_meta("grp_seq", str(gid))
    db.delete_meta(f"grp:{gid - GROUP_KEEP}")
    head = "rep" if repeat else "fri" if all(h.days == (4,) for h in habit_list) else "ask"
    record = {"day": day.toordinal(), "ids": [h.id for h in habit_list], "head": head}
    db.set_meta(f"grp:{gid}", json.dumps(record))
    return gid


def group_record(gid: int) -> dict | None:
    try:
        record = json.loads(db.get_meta(f"grp:{gid}") or "")
        return record if record["head"] in HEADINGS else None
    except (ValueError, KeyError, TypeError):
        return None


def group_view(gid: int, note: str = "") -> GroupView | None:
    """Сообщение группы по текущим отметкам. None — группа неизвестна или все дела удалены."""
    record = group_record(gid)
    if record is None:
        return None
    day = date.fromordinal(record["day"])
    lines, items = [], []
    for habit_id in record["ids"]:
        habit = get(habit_id)
        if habit is None:
            continue
        mark = marks_of(habit_id).get(day)
        title = escape(parsing.shorten(habit.title, 50))
        if mark and mark.status in CLOSED:
            lines.append(f"{MARKS[mark.status]} <s>{title}{progress(habit, mark)}</s>")
        else:
            lines.append(f"• {title}{progress(habit, mark)}")
            items.append((habit.id, habit.title))
    if not lines:
        return None
    text = "\n".join([HEADINGS[record["head"]], *lines] + ([note] if note else []))
    return GroupView(gid, day, text, tuple(items))


def group_has(gid: int, habit_id: int) -> bool:
    record = group_record(gid)
    return record is not None and habit_id in record["ids"]


def group_later(gid: int, now: datetime) -> datetime | None:
    """«+1 ч» всем ещё не отмеченным делам группы."""
    record = group_record(gid)
    if record is None:
        return None
    day, later = date.fromordinal(record["day"]), now + ASK_AGAIN
    for habit_id in record["ids"]:
        mark = marks_of(habit_id).get(day)
        if get(habit_id) and (mark is None or mark.status == "asked"):
            db.mark_habit(habit_id, day, "asked", later)
    return later


def group_ask(due: list[tuple[Habit, Ask]], day: date) -> Ask:
    """Одно сообщение на несколько дел, пришедших в одну минуту."""
    repeat = all(ask.text.startswith("❓") for _, ask in due)
    gid = make_group([h for h, _ in due], day, repeat)
    view = group_view(gid)
    return Ask(due[0][0].id, day, view.text, gid, tuple(h.id for h, _ in due))


# ---------- цикл проверки ----------

async def check_and_send(now: datetime, send: Callable[[Ask], Awaitable[None]]) -> int:
    """Дела, которым пора в эту минуту, уходят одним сообщением на день. Возвращает число дел."""
    by_day: dict[date, list[tuple[Habit, Ask]]] = {}
    marks_by_id = {}
    for habit in all_habits():
        marks_by_id[habit.id] = marks_of(habit.id)
        ask = next_ask(habit, marks_by_id[habit.id], now)
        if ask is not None:
            by_day.setdefault(ask.day, []).append((habit, ask))
    sent = 0
    for day, due in by_day.items():
        ask = due[0][1] if len(due) == 1 else group_ask(due, day)
        try:
            await send(ask)
        except Exception:
            log.exception("Не удалось отправить напоминание по расписанию %s", [h.id for h, _ in due])
            if ask.group:
                db.delete_meta(f"grp:{ask.group}")
            continue  # попробуем через минуту
        for habit, single in due:
            marks = marks_by_id[habit.id]
            asks = (marks[day].asks if day in marks else 0) + 1
            db.save_habit_ask(habit.id, day, ask_again_at(asks, now))
        sent += len(due)
    return sent
