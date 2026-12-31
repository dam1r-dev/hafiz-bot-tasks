"""Хафиз — Telegram-бот задач и дедлайнов. Запуск: python bot.py"""
import hashlib
import logging
import os
import re
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from html import escape, unescape
from pathlib import Path

from telegram import BotCommand, InputProfilePhotoStatic, Update
from telegram.constants import ChatAction, ParseMode
from telegram.error import BadRequest, TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    Defaults,
    MessageHandler,
    filters,
)

import ai
import backup
import config
import dayview
import db
import habits
import keyboards as kb
import parsing
import reminders

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
# httpx пишет в лог URL запросов, а в них токен бота; планировщик — две строки каждую минуту.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("apscheduler").setLevel(logging.WARNING)
log = logging.getLogger("hafiz")

AVATAR = Path(__file__).parent / "assets" / "avatar.jpg"
NO_CATEGORY = "Без категории"
MAX_TITLE = 200
MAX_LISTED = 30
CAPTION_LIMIT = 1000
PHOTO_CAPTION_MAX = 1024  # жёсткий лимит Telegram, в единицах UTF-16 без разметки
QUIET_ON = "🔕 Тихий режим: днём молчу, утром и в 22:00 пишу."
QUIET_OFF = "🔔 Обычный режим."
DATE_HINT = "Например: <i>завтра 18:00</i>, <i>пятница</i>, <i>17.12</i>, <i>17 декабря 9:30</i>"
NEW_HINT = "Напиши задачу и срок одним сообщением.\nНапример: <i>Сдать отчёт завтра 17:00</i>"
HABIT_HINT = (
    "Напиши дело, дни и время одним сообщением:\n"
    "<i>Таджвид каждый день 20:00</i>\n"
    "<i>Тренировка пн, ср, пт 19:00</i>\n\n"
    "Можно сразу несколько, каждое с новой строки."
)
YES = {"да", "д", "yes", "y", "ок", "ok", "верно"}

HELP = (
    "👋 Я <b>Хафиз</b>, помню твои дедлайны.\n\n"
    "Просто напиши задачу и срок:\n"
    "<i>Сдать отчёт завтра 17:00</i>\n"
    "<i>Позвонить в банк в пятницу</i>\n\n"
    "Напомню за день, за 3 часа и за 30 минут. "
    "Утром в 9:00 пришлю план с картинкой дня. /quiet — тихий режим.\n\n"
    "Для повторяющихся дел назови дни:\n"
    "<i>Таджвид каждый день 20:00</i>\n"
    "<i>Тренировка пн, ср, пт 19:00</i>\n"
    "Со счётчиком: <i>Истигфар 100 раз каждый день 21:00</i>. В 22:00 приходит итог дня.\n"
    "Дело со словом «пост» — постное: накануне спрошу, на закате скажу про ифтар.\n"
    "Раз в месяц: <i>Оплатить интернет каждое 5 число</i>.\n"
    "Копия базы: /backup, по воскресеньям приходит сама. Восстановить: /restore.\n\n"
    "«☀️ Сегодня» — всё, что нужно сделать сегодня.\n"
    "Остальное — кнопками внизу 👇"
)
DESCRIPTION = (
    "Помню твои дедлайны и напоминаю вовремя.\n\n"
    "Напиши задачу одним сообщением, например: «Сдать отчёт завтра 17:00»."
)
SHORT_DESCRIPTION = "Хафиз помнит твои дедлайны"
COMMANDS = [
    ("today", "Что сегодня"), ("list", "Мои задачи"), ("schedule", "Расписание"), ("add", "Новая задача"), ("done", "Отметить готовое"),
    ("ask", "Спросить AI"),
    ("categories", "Категории"), ("backup", "Копия базы"), ("restore", "Восстановить из копии"),
    ("help", "Как пользоваться"),
]
RESTORE_KINDS = ("restore", "rs_confirm")
BEYOND_NORM = "🤲 Норма есть. Остальное — между тобой и Аллахом."


def now() -> datetime:
    return datetime.now(config.TZ)


# ---------- вывод ----------

async def show(update: Update, text: str, markup=None) -> None:
    """По нажатию кнопки меняет то же сообщение, на текст — отвечает новым."""
    query = update.callback_query
    if query is None:
        await update.effective_message.reply_text(text, reply_markup=markup)
        return
    try:
        await query.edit_message_text(text, reply_markup=markup)
    except BadRequest as error:
        if "not modified" in str(error).lower():
            return
        # Старое сообщение нельзя изменить — отправляем новое.
        await update.effective_chat.send_message(text, reply_markup=markup)


def card_text(task) -> str:
    deadline = db.from_iso(task["deadline_at"])
    current = now()
    lines = [f"📌 <b>{escape(task['title'])}</b>"]
    if deadline is None:
        lines.append("📅 Без дедлайна, напоминать не буду")
    else:
        lines.append(f"📅 {parsing.format_when(deadline, current)}")
        left = deadline - current
        lines.append(f"{parsing.urgency(deadline, current)} " + (
            "Просрочено" if left <= timedelta(0) else f"Осталось {parsing.format_remaining(left)}"
        ))
    if task["repeat_day"]:
        lines.append(f"🔁 {parsing.format_monthly(task['repeat_day'])}")
    lines.append(f"📁 {escape(task['category'] or NO_CATEGORY)}")
    return "\n".join(lines)


async def show_card(update: Update, task_id: int, header: str = "", confirm: bool = False) -> None:
    task = db.get_task(task_id)
    markup = (
        kb.confirm_date(task_id) if confirm else kb.card(task_id, task["deadline_at"] is not None, bool(task["repeat_day"]))
    )
    await show(update, (f"{header}\n\n" if header else "") + card_text(task), markup)


def sorted_open_tasks() -> list:
    far = datetime.max.replace(tzinfo=config.TZ)
    return sorted(db.list_open_tasks(), key=lambda t: db.from_iso(t["deadline_at"]) or far)


async def show_list(update: Update) -> None:
    """Задачи по дням: просрочено, сегодня, завтра, позже, без срока."""
    tasks = sorted_open_tasks()
    if not tasks:
        await show(update, f"🎉 Задач нет.\n\n{NEW_HINT}")
        return
    current = now()
    groups: dict[str, list[str]] = defaultdict(list)
    for t in tasks[:MAX_LISTED]:
        deadline = db.from_iso(t["deadline_at"])
        title = escape(parsing.shorten(t["title"], 50)) + (" 🔁" if t["repeat_day"] else "")
        if deadline is None:
            groups["⚪️ Без срока"].append(f"• {title}")
            continue
        days = (deadline.date() - current.date()).days
        if deadline <= current:
            groups["‼️ Просрочено"].append(f"• {title} · {parsing.format_when(deadline, current)}")
        elif days <= 1:
            groups["🔴 Сегодня" if days == 0 else "🟡 Завтра"].append(f"• {deadline:%H:%M} {title}")
        else:
            groups["🟢 Позже"].append(f"• {title} · {parsing.format_dt(deadline, current)}")

    order = ("‼️ Просрочено", "🔴 Сегодня", "🟡 Завтра", "🟢 Позже", "⚪️ Без срока")
    blocks = [f"📋 <b>Задачи: {len(tasks)}</b>"]
    blocks += [f"<b>{name}</b>\n" + "\n".join(groups[name]) for name in order if groups[name]]
    if len(tasks) > MAX_LISTED:
        blocks.append(f"…и ещё {len(tasks) - MAX_LISTED}")
    await show(update, "\n\n".join(blocks), kb.tasks([(t["id"], t["title"]) for t in tasks], "task"))


async def show_done_picker(update: Update) -> None:
    tasks = sorted_open_tasks()
    if not tasks:
        await show(update, "🎉 Задач нет.")
        return
    await show(update, "Что готово?", kb.tasks([(t["id"], f"✅ {t['title']}") for t in tasks], "done"))


async def show_categories(update: Update, header: str = "") -> None:
    cats = db.list_categories()
    text = "📁 <b>Категории</b>\n" + ("\n".join(f"• {escape(c['name'])}" for c in cats) or "Пока пусто.")
    await show(update, (f"{header}\n\n" if header else "") + text, kb.categories(cats))


# ---------- AI ----------

async def answer_question(update: Update, context, question: str) -> None:
    try:
        await update.effective_chat.send_action(ChatAction.TYPING)
    except TelegramError:
        pass  # без «печатает…» тоже ответим
    await update.effective_chat.send_message(await ai.ask(question, context.user_data, now()))


async def ask_ai(update: Update, context, question: str) -> None:
    """Модель думает до пары минут: кнопки и сообщения в это время должны работать."""
    context.user_data.pop("pending", None)
    coroutine = answer_question(update, context, question)
    if context.application.running:
        context.application.create_task(coroutine, update=update)
    else:
        await coroutine


async def wait_question(update: Update, context) -> None:
    """Следующий текст уйдёт в AI. Отдельное сообщение, чтобы «Сегодня» осталось на месте."""
    if not ai.enabled():
        await update.effective_chat.send_message(ai.OFF)
        return
    context.user_data["pending"] = {"kind": "ai"}
    await update.effective_chat.send_message(ai.PROMPT)


# ---------- действия ----------

def apply_deadline(task_id: int, deadline: datetime) -> None:
    db.set_deadline(task_id, deadline, reminders.initial_stage(deadline, now()))


async def create(update: Update, context, text: str) -> None:
    """Повторяющееся дело уходит в расписание, раз в месяц — особая задача, остальное — обычная."""
    if items := schedules_in(text):
        await create_habits(update, context, items)
    elif monthly := parsing.parse_monthly(text):
        await create_monthly(update, context, monthly)
    else:
        await create_task(update, context, text)


async def create_task(update: Update, context, text: str) -> None:
    """«Сдать отчёт завтра 17:00» → задача с дедлайном и карточка для проверки."""
    context.user_data.pop("pending", None)
    title, deadline = parsing.split_task(text, now())
    if not title:
        await show(update, f"Вижу дату, но не вижу задачу.\n{NEW_HINT}")
        return
    if len(title) > MAX_TITLE:
        await show(update, f"Слишком длинное название, максимум {MAX_TITLE} символов.")
        return

    task_id = db.add_task(title, now())
    if deadline is not None and deadline > now():
        apply_deadline(task_id, deadline)
        await show_card(update, task_id, "Записал. Всё верно?", confirm=True)
        return

    question = "Это время уже прошло. Когда дедлайн?" if deadline else "Когда дедлайн?"
    context.user_data["pending"] = {"kind": "date", "id": task_id}
    await show(
        update, f"📌 <b>{escape(title)}</b>\n{question}\n\nВыбери или напиши. {DATE_HINT}",
        kb.dates(task_id, None, now()),
    )


async def create_monthly(update: Update, context, item: parsing.Monthly) -> None:
    """«Оплатить интернет каждое 5 число» → задача, которая сама возвращается каждый месяц."""
    context.user_data.pop("pending", None)
    if not item.title:
        await show(update, f"Вижу дату, но не вижу задачу.\n{NEW_HINT}")
        return
    if len(item.title) > MAX_TITLE:
        await show(update, f"Слишком длинное название, максимум {MAX_TITLE} символов.")
        return
    task_id = db.add_task(item.title, now())
    deadline = parsing.next_monthly(item.day, item.at, now())
    apply_deadline(task_id, deadline)
    db.set_repeat(task_id, item.day, deadline)
    await show_card(update, task_id, "Записал, повторяется каждый месяц. Всё верно?", confirm=True)


async def change_date(update: Update, context, task_id: int, text: str) -> None:
    deadline = parsing.parse_deadline(text, now())
    if deadline is None or deadline <= now():
        problem = "Не понял дату." if deadline is None else "Это время уже прошло."
        await show(update, f"{problem} {DATE_HINT}", kb.back_to_task(task_id))
        return
    context.user_data.pop("pending", None)
    apply_deadline(task_id, deadline)
    await show_card(update, task_id, "Записал дедлайн. Всё верно?", confirm=True)


async def add_category(update: Update, name: str) -> bool:
    if len(name) > 40:
        await show(update, "Слишком длинное название, максимум 40 символов.", kb.back_to_categories())
        return False
    if name.casefold() == NO_CATEGORY.casefold() or db.find_category(name):
        await show(update, "Такая категория уже есть.", kb.back_to_categories())
        return False
    db.add_category(name)
    await show_categories(update, f"➕ Добавил: {escape(name)}")
    return True


def next_time_note(task_id: int) -> str:
    """Строка про следующий раз у повторяющейся задачи, которую только что отметили."""
    task = db.get_task(task_id)
    nxt = db.get_task(task["next_id"]) if task and task["next_id"] else None
    if nxt is None or nxt["deadline_at"] is None:
        return ""
    return f"\n🔁 Следующий раз: {parsing.format_date(db.from_iso(nxt['deadline_at']), now())}"


async def mark_done(update: Update, task) -> None:
    note = next_time_note(task["id"]) if db.set_done(task["id"], now()) else ""
    await show(update, f"✅ Готово: <s>{escape(task['title'])}</s>{note}", kb.done(task["id"]))


# ---------- хвосты ----------

def tails_markup(overdue: list[reminders.TaskState]):
    return kb.tails([(t.id, t.title) for t in overdue[:reminders.TAILS_MAX]])


async def handle_tails_button(update: Update, action: str, task_id: int) -> None:
    task = db.get_task(task_id)
    current = now()
    header = ""
    if task is not None and action == "tl_done":
        if db.set_done(task_id, current):
            header = f"✅ {escape(task['title'])}{next_time_note(task_id)}"
    elif task is not None and not task["done_at"]:
        old = db.from_iso(task["deadline_at"])
        # Старая кнопка не должна тянуть на сегодня уже перенесённую задачу.
        if old is not None and old <= current:
            new = datetime.combine(current.date(), old.astimezone(config.TZ).time(), tzinfo=config.TZ)
            if new <= current:
                new = datetime.combine(current.date(), time(23, 59), tzinfo=config.TZ)
            apply_deadline(task_id, new)
            header = f"📅 {escape(task['title'])} — {parsing.format_when(new, current)}"

    tasks = [reminders.state_from_row(row) for row in db.tasks_for_reminders()]
    overdue = reminders.overdue_tasks(tasks, current)
    text = reminders.tails_text(overdue, current) if overdue else "Хвостов нет, машаАллах! 🎉"
    text = f"{header}\n\n{text}" if header else text
    markup = tails_markup(overdue) if overdue else None
    message = update.callback_query.message
    if not getattr(message, "photo", None):
        await show(update, text, markup)
        return
    # Утреннюю картинку не трогаем: разбор переезжает в отдельное текстовое сообщение.
    bot_ = update.get_bot()
    if db.get_meta("msg:tails") == str(message.message_id):
        db.delete_meta("msg:tails")
        try:
            await update.callback_query.edit_message_reply_markup(kb.morning([]))
        except TelegramError:
            pass
    await send_replacing(bot_, "msg:tails", text, markup)


# ---------- сегодня ----------

async def show_today(update: Update, header: str = "") -> None:
    """Расписание и задачи на сегодня одним списком по времени."""
    current = now()
    today = current.date()
    day_start = datetime.combine(today, time(0), tzinfo=config.TZ)
    day_end = day_start + timedelta(days=1)
    # (время, порядок, строка, кнопка или None)
    plan: list[tuple[time, int, str, tuple[str, str] | None]] = []
    overdue, buttons = [], []

    for habit in habits.all_habits():
        if not habit.ready or habit.paused or today.weekday() not in habit.days:
            continue
        mark = habits.marks_of(habit.id).get(today)
        status = mark.status if mark else None
        line = f"{habit.at:%H:%M} {escape(parsing.shorten(habit.title, 50))}{habits.progress(habit, mark)}"
        note = habits.fast_note(habit, status, today)
        if status in habits.CLOSED:
            plan.append((habit.at, 1, f"{habits.MARKS[status]} <s>{line}</s>{note}", None))
        else:
            # У счётчика «✅» открывает карточку с кнопками +N.
            action = "t_hc" if habit.target else "t_h"
            button = (f"{habit.at:%H:%M} {habit.title}", f"{action}:{habit.id}:{today.toordinal()}")
            plan.append((habit.at, 0, f"🔁 {line}{note}", button))

    for task in db.list_open_tasks():
        deadline = db.from_iso(task["deadline_at"])
        if deadline is None or deadline >= day_end:
            continue
        title = escape(parsing.shorten(task["title"], 50))
        button = (task["title"], f"t_t:{task['id']}")
        if deadline <= current:
            overdue.append((deadline, f"‼️ {title} · {parsing.format_when(deadline, current)}", button))
        else:
            plan.append((deadline.time(), 0, f"📌 {deadline:%H:%M} {title}",
                         (f"{deadline:%H:%M} {task['title']}", button[1])))
    for task in db.tasks_done_between(day_start, day_end):
        deadline = db.from_iso(task["deadline_at"])
        at = deadline.time() if deadline and deadline.date() == today else time(23, 59, 59)
        prefix = f"{deadline:%H:%M} " if at.second == 0 else ""
        plan.append((at, 1, f"✅ <s>{prefix}{escape(parsing.shorten(task['title'], 50))}</s>", None))

    overdue.sort(key=lambda o: o[0])
    plan.sort(key=lambda p: (p[0], p[1]))
    buttons = [o[2] for o in overdue] + [p[3] for p in plan if p[3]]
    done = sum(1 for p in plan if p[2].startswith("✅"))  # ⏭ и ❌ отмечены, но не сделаны
    total = len(plan) + len(overdue)

    title = f"☀️ <b>Сегодня, {parsing.format_dt(current).rsplit(',', 1)[0]}</b>"
    blocks = [f"{header}\n\n{title}" if header else title]
    quiet = db.is_quiet()
    if not total:
        blocks.append(f"На сегодня ничего нет 🎉\n\n{NEW_HINT}")
        await show(update, "\n\n".join(blocks), kb.today([], quiet=quiet))
        return
    if overdue:
        blocks.append("<b>Просрочено</b>\n" + "\n".join(o[1] for o in overdue))
    if plan:
        blocks.append("\n".join(p[2] for p in plan))
    if buttons:
        blocks.append(f"Сделано {done} из {total}. Отметить 👇")
    else:
        blocks.append(f"Сделано {done} из {total}" + (", машаАллах! 🎉" if done == total else ""))
    await show(update, "\n\n".join(blocks), kb.today(buttons, fix=bool(today_marked()), quiet=quiet))


def toggle_quiet() -> str:
    """Переключает тихий режим, возвращает ответ."""
    if db.is_quiet():
        db.delete_meta("quiet")
        return QUIET_OFF
    db.set_meta("quiet", "1")
    return QUIET_ON


def today_marked() -> list[tuple[str, str]]:
    """Что сегодня уже отмечено: (подпись, callback_data) для снятия отметки."""
    current = now()
    today = current.date()
    day_start = datetime.combine(today, time(0), tzinfo=config.TZ)
    items: list[tuple[time, str, str]] = []
    for habit in habits.all_habits():
        if not habit.ready or habit.paused or today.weekday() not in habit.days:
            continue
        mark = habits.marks_of(habit.id).get(today)
        if mark and mark.status in habits.CLOSED:
            items.append((habit.at, f"{habits.MARKS[mark.status]} {habit.at:%H:%M} {habit.title}",
                          f"t_hu:{habit.id}:{today.toordinal()}"))
    for task in db.tasks_done_between(day_start, day_start + timedelta(days=1)):
        deadline = db.from_iso(task["deadline_at"])
        at = deadline.time() if deadline and deadline.date() == today else time(23, 59, 59)
        items.append((at, f"✅ {task['title']}", f"t_tu:{task['id']}"))
    items.sort(key=lambda i: i[0])
    return [(label, data) for _, label, data in items]


async def show_today_fix(update: Update) -> None:
    items = today_marked()
    text = "✏️ Какую отметку снять?\nДело вернётся в список, и его можно отметить заново." if items \
        else "Сегодня пока ничего не отмечено."
    await show(update, text, kb.today_fix(items))


# ---------- расписание ----------

async def show_habits(update: Update, header: str = "") -> None:
    items = habits.all_habits()
    prefix = f"{header}\n\n" if header else ""
    if not items:
        await show(update, f"{prefix}🔁 <b>Расписание</b>\nПока пусто.\n\n{HABIT_HINT}", kb.habits([]))
        return
    today = now().date()
    blocks = [
        "🔁 <b>Расписание</b>",
        "<b>Сегодня</b>\n" + ("\n".join(habits.today_lines(now())) or "Свободный день"),
    ]
    lines = ["<b>Все дела</b>"]
    for habit in items:
        line = f"• {escape(parsing.shorten(habit.title, 50))}\n      <i>{habit_when(habit)}</i>"
        if days := habits.streak(habits.marks_of(habit.id), today):
            line += f" · 🔥 {days}"
        lines.append(line)
    blocks.append("\n".join(lines))
    blocks.append("Нажми на дело, чтобы отметить или изменить 👇")
    await show(update, prefix + "\n\n".join(blocks), kb.habits([(h.id, h.title) for h in items]))


def habit_when(habit: habits.Habit) -> str:
    if not habit.days:
        return "⚠️ не выбраны дни"
    if habit.at is None:
        return f"{parsing.format_days(habit.days)}, ⚠️ не выбрано время"
    text = f"{parsing.format_days(habit.days)}, {habit.at:%H:%M}"
    return f"{text} · на паузе" if habit.paused else text


async def show_habit(update: Update, habit_id: int, header: str = "") -> None:
    habit, today = habits.get(habit_id), now().date()
    marks = habits.marks_of(habit_id)
    status = marks[today].status if today in marks else None
    lines = [f"🔁 <b>{escape(habit.title)}</b>", f"📅 {habit_when(habit)}"]
    if habit.target:
        lines.append(f"🔢 Счётчик: цель {habit.target} в день" + (
            f", сегодня {marks[today].count}" if today in marks else ""))
    if status in habits.CLOSED:
        lines.append({"done": "✅ Сегодня сделано", "skipped": "⏭ Сегодня пропуск",
                      "missed": "❌ Сегодня не сделано"}[status])
    is_today = habit.ready and not habit.paused and today.weekday() in habit.days
    if habit.fasting and is_today and status not in ("skipped", "missed"):
        lines.append(f"🌙 Ифтар сегодня ≈{habits.iftar_at(today):%H:%M}")
    if upcoming := habits.next_time(habit, status, now()):
        lines.append(f"🔔 Напомню: {parsing.format_when(upcoming, now())}")
    if days := habits.streak(marks, today):
        lines.append(f"🔥 Подряд: {days}")
    week = habits.tally(marks, habits.week_start(today), today, today)
    month = habits.tally(marks, today - timedelta(days=29), today, today)
    if month[1]:
        lines.append(f"📊 Неделя: {week[0]}/{week[1]} · 30 дней: {habits.percent(*month)}")
    on_day = habit.ready and today.weekday() in habit.days
    await show(
        update, (f"{header}\n\n" if header else "") + "\n".join(lines),
        kb.habit_card(habit_id, habit.ready, habit.paused, today if on_day else None,
                      status if status in habits.CLOSED else None, habit.target,
                      habit.fasting if parsing.has_post_word(habit.title) else None),
    )


async def ask_habit_days(update: Update, context, habit: habits.Habit, header: str = "") -> None:
    context.user_data["pending"] = {"kind": "h_days", "id": habit.id}
    await show(
        update, f"{header}🔁 <b>{escape(habit.title)}</b>\nВ какие дни? Отметь кнопками "
        "или напиши, например: <i>пн, ср, пт</i>",
        kb.habit_days(habit.id, habit.days),
    )


async def ask_habit_time(update: Update, context, habit: habits.Habit, header: str = "") -> None:
    context.user_data["pending"] = {"kind": "h_time", "id": habit.id}
    await show(
        update, f"{header}🔁 <b>{escape(habit.title)}</b>\n"
        "Во сколько напоминать? Выбери или напиши, например: <i>19:30</i>",
        kb.habit_times(habit.id),
    )


async def next_habit_step(update: Update, context, habit_id: int, header: str) -> None:
    """Спрашивает недостающее, а когда всё есть — показывает карточку."""
    habit = habits.get(habit_id)
    if not habit.days:
        await ask_habit_days(update, context, habit)
    elif habit.at is None:
        await ask_habit_time(update, context, habit)
    else:
        await show_habit(update, habit_id, header)


def schedules_in(text: str) -> list[parsing.Schedule]:
    """Повторяющиеся дела из сообщения; пусто, если это обычная задача.

    Несколько строк — несколько дел, но только если повторяется каждая.
    """
    lines = [line for line in text.splitlines() if line.strip()]
    if len(lines) > 1:
        found = [parsing.parse_schedule(line) for line in lines]
        if all(s.recurring and s.title for s in found):
            return found
    single = parsing.parse_schedule(text)
    return [single] if single.recurring else []


async def create_habits(update: Update, context, items: list[parsing.Schedule]) -> None:
    if not all(s.title for s in items):
        await show(update, f"Вижу расписание, но не вижу дела.\n{HABIT_HINT}")
        return
    if any(len(s.title) > MAX_TITLE for s in items):
        await show(update, f"Слишком длинное название, максимум {MAX_TITLE} символов.")
        return
    context.user_data.pop("pending", None)
    ids = [
        db.add_habit(s.title, "".join(map(str, s.days)), f"{s.at:%H:%M}" if s.at else None, now(),
                     parsing.counter_target(s.title))
        for s in items
    ]
    if len(ids) == 1:
        await next_habit_step(update, context, ids[0], "Добавил в расписание.")
    else:
        await show_habits(update, f"Добавил в расписание: {len(ids)}.")


async def handle_habit_button(update: Update, context, action: str, args: list[int]) -> str | None:
    habit_id = args[0]
    habit = habits.get(habit_id)
    if habit is None:
        await show(update, "Этого дела уже нет.", kb.to_habits())
        return None
    title = escape(habit.title)
    if action in ("h_done", "h_miss", "h_skip", "h_later", "h_undo"):
        await answer_habit(update, habit, action, date.fromordinal(args[1]))
    elif action in ("h_add", "h_addc"):
        await add_to_counter(update, habit, date.fromordinal(args[1]), args[2], card=action == "h_addc")
    elif action == "h_fast":
        db.set_habit_fasting(habit_id, not habit.fasting)
        await show_habit(update, habit_id, "🌙 Пост включён: напомню накануне и скажу про ифтар"
                         if not habit.fasting else "🌙 Пост выключен")
    elif action == "h_goal":
        context.user_data["pending"] = {"kind": "h_goal", "id": habit_id}
        await show(update, f"🔢 <b>{title}</b>\nСколько раз в день? Например: <i>100</i>.\n"
                   "Напиши 0, чтобы убрать счётчик.", kb.back_to_habit(habit_id))
    elif action == "habit":
        await show_habit(update, habit_id)
    elif action == "h_days":
        await ask_habit_days(update, context, habit)
    elif action in ("h_day", "h_all"):
        days = set(parsing.EVERY_DAY) if action == "h_all" else set(habit.days) ^ {args[1]}
        habits.save_schedule(habit, now(), days=days)
        await ask_habit_days(update, context, habits.get(habit_id))
    elif action == "h_ok":
        if not habit.days:
            context.user_data["pending"] = {"kind": "h_days", "id": habit_id}
            return "Выбери хотя бы один день."
        await next_habit_step(update, context, habit_id, "✅ Расписание записано")
    elif action == "h_time":
        await ask_habit_time(update, context, habit)
    elif action == "h_at":
        habits.save_schedule(habit, now(), at=time(*divmod(args[1], 60)))
        await next_habit_step(update, context, habit_id, "✅ Расписание записано")
    elif action == "h_pause":
        habits.save_schedule(habit, now(), paused=not habit.paused)
        await show_habit(update, habit_id, "▶️ Снова напоминаю" if habit.paused else "⏸ На паузе, не напоминаю")
    elif action == "h_name":
        context.user_data["pending"] = {"kind": "h_name", "id": habit_id}
        await show(update, f"Сейчас: <b>{title}</b>\nНапиши новое название.", kb.back_to_habit(habit_id))
    elif action == "h_del":
        await show(
            update, f"Удалить «{title}» из расписания?\nОтметки тоже удалятся.",
            kb.confirm_habit_delete(habit_id),
        )
    elif action == "h_delyes":
        db.delete_habit(habit_id)
        await show(update, f"🗑 Удалил: {title}", kb.to_habits())
    return None


def done_text(habit: habits.Habit) -> str:
    count = habits.streak(habits.marks_of(habit.id), now().date())
    text = f"✅ <b>{escape(habit.title)}</b> — сделано!" + (f"\n🔥 Подряд: {count}" if count > 1 else "")
    return text + (f"\n{BEYOND_NORM}" if habit.target else "")


async def answer_habit(update: Update, habit: habits.Habit, action: str, day: date) -> None:
    title = escape(habit.title)
    if action == "h_done":
        habits.mark_done(habit, day)
        await show(update, done_text(habit), kb.habit_answered(habit.id, day))
    elif action == "h_miss":
        db.mark_habit(habit.id, day, "missed")
        await show(update, f"❌ <b>{title}</b> — не сделано, учёл в статистике",
                   kb.habit_answered(habit.id, day))
    elif action == "h_skip":
        db.mark_habit(habit.id, day, "skipped")
        await show(update, f"⏭ <b>{title}</b> — в этот раз пропускаем", kb.habit_answered(habit.id, day))
    elif action == "h_later":
        later = now() + habits.ASK_AGAIN
        db.mark_habit(habit.id, day, "asked", later)
        await show(update, f"⏰ <b>{title}</b>\nНапомню в {later:%H:%M}", kb.habit_ask(habit.id, day, habit.target))
    else:
        habits.undo(habit, day, now())
        await show(update, f"❓ <b>{title}</b>\nОтметку снял.", kb.habit_ask(habit.id, day, habit.target))


async def add_to_counter(update: Update, habit: habits.Habit, day: date, amount: int, card: bool) -> None:
    """+N: дошли до цели — дело сделано, иначе обновляем то же сообщение."""
    before = habits.marks_of(habit.id).get(day)
    was_done = before is not None and before.status == "done"
    mark = habits.add_count(habit, day, amount, now())
    if mark.status == "done" and habit.target:
        text = f"✅ <b>{escape(habit.title)}</b>\n{BEYOND_NORM}" if was_done else done_text(habit)
        await show(update, text, kb.habit_answered(habit.id, day))
    elif card:
        await show_habit(update, habit.id)
    else:
        await show(update, habits.ask_text(habit, mark.asks, mark.count),
                   kb.habit_ask(habit.id, day, habit.target))


def evening_markup(view: habits.Evening):
    return kb.evening(view.day, list(view.items))


async def show_evening(update: Update, day: date) -> None:
    view = habits.evening_view(day)
    await show(update, view.text, evening_markup(view))


async def show_group(update: Update, gid: int, note: str = "") -> str | None:
    view = habits.group_view(gid, note)
    if view is None:
        return "Это напоминание устарело."
    await show(update, view.text, kb.group(gid, list(view.items)))
    return None


async def set_goal(update: Update, context, habit: habits.Habit, text: str) -> None:
    if not (text.isascii() and text.isdigit() and int(text) <= parsing.MAX_COUNTER):
        await show(update, f"Нужно целое число от 0 до {parsing.MAX_COUNTER}. Например: <i>100</i>",
                   kb.back_to_habit(habit.id))
        return
    context.user_data.pop("pending", None)
    target = int(text) or None
    db.set_habit_target(habit.id, target)
    await show_habit(update, habit.id, f"🔢 Цель: {target} в день" if target else "🔢 Счётчик убран")


async def on_habit_text(update: Update, context, pending: dict, text: str) -> None:
    """Ответ на вопрос про дни, время или название."""
    habit = habits.get(pending["id"])
    if habit is None:
        context.user_data.pop("pending", None)
        await show(update, "Этого дела уже нет.", kb.to_habits())
        return
    if pending["kind"] == "h_name":
        title = " ".join(text.split())
        if len(title) > MAX_TITLE:
            await show(update, f"Слишком длинно, максимум {MAX_TITLE} символов.", kb.back_to_habit(habit.id))
            return
        context.user_data.pop("pending", None)
        db.rename_habit(habit.id, title)
        await show_habit(update, habit.id, "✏️ Переименовал")
        return

    if pending["kind"] == "h_goal":
        await set_goal(update, context, habit, text.strip())
        return

    answer = parsing.parse_schedule(text)
    if answer.recurring and answer.title:  # вместо ответа пришло новое дело
        await create_habits(update, context, schedules_in(text))
        return
    if pending["kind"] == "h_days":
        if not answer.days or answer.title:
            await ask_habit_days(update, context, habit, "Не понял дни.\n\n")
            return
        habits.save_schedule(habit, now(), days=answer.days, at=answer.at)
    else:
        at = parsing.parse_time(text)
        if at is None:
            await ask_habit_time(update, context, habit, "Не понял время.\n\n")
            return
        habits.save_schedule(habit, now(), at=at)
    context.user_data.pop("pending", None)
    await next_habit_step(update, context, habit.id, "✅ Расписание записано")


# ---------- кнопки ----------

async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if update.effective_chat is None or update.effective_chat.id != config.OWNER_CHAT_ID:
        return
    action, *args = query.data.split(":")
    pending = context.user_data.pop("pending", None)  # любое нажатие отменяет ожидание текста
    alert = None
    try:
        if action == "rs_yes":
            alert = await confirm_restore(update, pending)
        else:
            alert = await handle_button(update, context, action, [int(a) for a in args])
    finally:
        try:
            await query.answer(alert, show_alert=bool(alert))
        except BadRequest:
            pass  # нажатие устарело: бот был выключен


async def handle_button(update: Update, context, action: str, args: list[int]) -> str | None:
    """Возвращает текст всплывающего предупреждения или None."""
    if action == "list":
        await show_list(update)
    elif action == "today":
        await show_today(update)
    elif action == "quiet":
        await show_today(update, toggle_quiet())
    elif action == "ask":
        await wait_question(update, context)
    elif action == "dayimg":
        await send_replacing(update.get_bot(), "msg:dayimg", "", photo=dayview.image(now()))
    elif action in ("t_h", "t_hx"):
        habit, status = habits.get(args[0]), "done" if action == "t_h" else "missed"
        if habit is not None and status == "done":
            habits.mark_done(habit, date.fromordinal(args[1]))
        elif habit is not None:
            db.mark_habit(habit.id, date.fromordinal(args[1]), status)
        await show_today(update, f"{habits.MARKS[status]} {escape(habit.title)}" if habit else "Этого дела уже нет.")
    elif action == "t_hc":
        if habits.get(args[0]) is None:
            await show_today(update, "Этого дела уже нет.")
        else:
            await show_habit(update, args[0])
    elif action in ("ev_done", "ev_miss"):
        habit = habits.get(args[0])
        if habit is not None and action == "ev_done":
            habits.mark_done(habit, date.fromordinal(args[1]))
        elif habit is not None:
            db.mark_habit(habit.id, date.fromordinal(args[1]), "missed")
        await show_evening(update, date.fromordinal(args[1]))
    elif action in ("g_done", "g_miss", "g_later"):
        return await handle_group_button(update, action, args)
    elif action == "t_fix":
        await show_today_fix(update)
    elif action == "t_hu":
        habit = habits.get(args[0])
        if habit is not None:
            habits.undo(habit, date.fromordinal(args[1]), now())
        await show_today(update, f"↩️ Снял отметку: {escape(habit.title)}" if habit else "Этого дела уже нет.")
    elif action == "t_tu":
        task = db.get_task(args[0])
        if task is not None:
            db.reopen_task(task["id"])
        await show_today(update, f"↩️ Вернул в работу: {escape(task['title'])}" if task else "Этой задачи уже нет.")
    elif action == "t_t":
        task = db.get_task(args[0])
        note = next_time_note(task["id"]) if task and db.set_done(task["id"], now()) else ""
        await show_today(update, f"✅ {escape(task['title'])}{note}" if task else "Этой задачи уже нет.")
    elif action in ("tl_done", "tl_today"):
        await handle_tails_button(update, action, args[0])
    elif action == "rs_no":
        await show(update, "Отменено, ничего не менял.")
    elif action == "pickdone":
        await show_done_picker(update)
    elif action == "cats":
        await show_categories(update)
    elif action == "catnew":
        context.user_data["pending"] = {"kind": "category"}
        await show(update, "Как назвать категорию?", kb.back_to_categories())
    elif action == "habits":
        await show_habits(update)
    elif action == "hstats":
        text = habits.stats_text(now()) or (
            "📊 Пока нечего считать.\nСтатистика появится после первых отметок «Сделано»."
        )
        await show(update, text, kb.stats())
    elif action == "hchart":
        image, days = habits.week_chart(habits.week_start(now().date()), now())
        await update.effective_chat.send_photo(image, caption=days or None)
    elif action == "hmonth":
        report = habits.month_chart(now().year, now().month, now())
        if report is None:
            return "В этом месяце пока нечего считать."
        await send_report(update.get_bot(), report[1], report[0])
    elif action in ("f_yes", "f_no", "f_undo"):
        return await handle_fast_button(update, action, date.fromordinal(args[0]))
    elif action == "habitnew":
        context.user_data["pending"] = {"kind": "h_new"}
        await show(update, HABIT_HINT, kb.to_habits())
    elif action == "habit" or action.startswith("h_"):
        return await handle_habit_button(update, context, action, args)
    elif action in ("catdel", "catdelyes"):
        return await handle_category_delete(update, args[0], confirmed=action == "catdelyes")
    else:
        return await handle_task_button(update, context, action, args)
    return None


async def handle_fast_button(update: Update, action: str, day: date) -> str | None:
    """Вечерний вопрос про пост: «Буду», «Не в этот раз» и отмена пропуска."""
    if action == "f_yes":
        await show(update, habits.fast_yes_text(day))
    elif action == "f_no":
        if not habits.fast_skip(day):
            return "Уже отмечено или дела больше нет."
        await show(update, f"⏭ Пост ({parsing.weekday_name(day).lower()}) пропускаем.", kb.fast_skipped(day))
    else:
        habits.fast_unskip(day, now())
        await show(update, habits.fast_eve_text(day), kb.fast_eve(day))
    return None


async def handle_group_button(update: Update, action: str, args: list[int]) -> str | None:
    gid = args[0]
    if habits.group_view(gid) is None:
        return "Это напоминание устарело."
    if action == "g_later":
        later = habits.group_later(gid, now())
        return await show_group(update, gid, f"⏰ Напомню в {later:%H:%M}")
    habit, record = habits.get(args[1]), habits.group_record(gid)
    if habit is None or not habits.group_has(gid, habit.id):
        return "Этого дела уже нет."
    day = date.fromordinal(record["day"])
    if action == "g_done":
        habits.mark_done(habit, day)
    else:
        db.mark_habit(habit.id, day, "missed")
    return await show_group(update, gid)


async def handle_category_delete(update: Update, category_id: int, confirmed: bool) -> None:
    cat = db.get_category(category_id)
    if cat is None:
        await show_categories(update)
    elif confirmed:
        moved = db.delete_category(category_id)
        note = f" Задач перенёс в «{NO_CATEGORY}»: {moved}." if moved else ""
        await show_categories(update, f"🗑 Удалил: {escape(cat['name'])}.{note}")
    else:
        await show(
            update, f"Удалить категорию «{escape(cat['name'])}»?\nЗадачи из неё останутся.",
            kb.confirm_category_delete(category_id),
        )


async def handle_task_button(update: Update, context, action: str, args: list[int]) -> str | None:
    task_id = args[0]
    task = db.get_task(task_id)
    if task is None:
        await show(update, "Этой задачи уже нет.", kb.to_list())
        return None
    if action == "undo":
        db.reopen_task(task_id)
        await show_card(update, task_id, "↩️ Вернул в список")
        return None
    if action == "delyes":
        db.delete_task(task_id)
        await show(update, f"🗑 Удалил: {escape(task['title'])}", kb.to_list())
        return None
    if task["done_at"]:
        await show(update, f"✅ Уже готово: <s>{escape(task['title'])}</s>", kb.done(task_id))
        return None

    deadline = db.from_iso(task["deadline_at"])
    if action == "task":
        await show_card(update, task_id)
    elif action == "done":
        await mark_done(update, task)
    elif action == "hour":
        # Просроченной задаче даём час от текущего момента, а не от старого дедлайна.
        new = max(deadline or now(), now()) + timedelta(hours=1)
        apply_deadline(task_id, new)
        await show_card(update, task_id, "⏰ Дедлайн сдвинут на час")
    elif action == "move":
        context.user_data["pending"] = {"kind": "date", "id": task_id}
        await show(
            update, f"📌 <b>{escape(task['title'])}</b>\nКогда дедлайн?\n\nВыбери или напиши. {DATE_HINT}",
            kb.dates(task_id, deadline, now()),
        )
    elif action == "set":
        new = datetime.fromtimestamp(args[1], config.TZ)
        if new <= now():
            return "Это время уже прошло, выбери другое."
        apply_deadline(task_id, new)
        await show_card(update, task_id, "✅ Дедлайн записан")
    elif action == "cat":
        await show(
            update, f"📌 <b>{escape(task['title'])}</b>\nВ какую категорию?",
            kb.choose_category(task_id, db.list_categories()),
        )
    elif action == "setcat":
        if args[1] and db.get_category(args[1]) is None:
            return "Этой категории уже нет."
        db.set_task_category(task_id, args[1] or None)
        await show_card(update, task_id)
    elif action == "norepeat":
        db.set_repeat(task_id, None)
        await show_card(update, task_id, "🔁 Больше не повторяется")
    elif action == "name":
        context.user_data["pending"] = {"kind": "name", "id": task_id}
        await show(
            update, f"Сейчас: <b>{escape(task['title'])}</b>\nНапиши новое название.",
            kb.back_to_task(task_id),
        )
    elif action == "del":
        await show(update, f"Удалить «{escape(task['title'])}»?", kb.confirm_delete(task_id))
    return None


# ---------- текст ----------

async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = update.effective_message.text.strip()
    if text in (kb.MENU_TODAY, kb.MENU_LIST, kb.MENU_HABITS, kb.MENU_NEW, kb.MENU_CATS):
        context.user_data.pop("pending", None)
        if text == kb.MENU_TODAY:
            await show_today(update)
        elif text == kb.MENU_LIST:
            await show_list(update)
        elif text == kb.MENU_HABITS:
            await show_habits(update)
        elif text == kb.MENU_CATS:
            await show_categories(update)
        else:
            await show(update, NEW_HINT)
        return

    pending = context.user_data.get("pending")
    if pending is not None and pending["kind"] in RESTORE_KINDS:
        context.user_data.pop("pending", None)  # вместо файла пришёл текст
        pending = None
    if pending is None:
        if text.lower().strip(".!") in YES:
            await show(update, "👍")  # привычка подтверждать дату словом «да»
            return
        if text.endswith("?") and ai.enabled():
            await ask_ai(update, context, text)
            return
        await create(update, context, text)
        return

    if pending["kind"] == "ai":
        await ask_ai(update, context, text)
        return

    if pending["kind"] == "h_new":
        # Здесь и «Футбол сб 10:00» — повторяющееся дело, а не разовая задача.
        if parsing.parse_monthly(text) and not schedules_in(text):
            await create(update, context, text)
        else:
            await create_habits(update, context, schedules_in(text) or [parsing.parse_schedule(text)])
        return
    if pending["kind"].startswith("h_"):
        await on_habit_text(update, context, pending, text)
        return
    if pending["kind"] == "category":
        if await add_category(update, " ".join(text.split())):
            context.user_data.pop("pending", None)
        return

    task_id = pending["id"]
    if db.get_task(task_id) is None:
        context.user_data.pop("pending", None)
        await show(update, "Этой задачи уже нет.", kb.to_list())
        return
    if pending["kind"] == "name":
        title = " ".join(text.split())
        if len(title) > MAX_TITLE:
            await show(update, f"Слишком длинно, максимум {MAX_TITLE} символов.", kb.back_to_task(task_id))
            return
        context.user_data.pop("pending", None)
        db.rename_task(task_id, title)
        await show_card(update, task_id, "✏️ Переименовал")
        return

    # Ждём дату, но пришла новая задача со сроком — записываем её.
    title, deadline = parsing.split_task(text, now())
    if (title and deadline is not None) or any(s.title for s in schedules_in(text)) \
            or parsing.parse_monthly(text):
        await create(update, context, text)
        return
    await change_date(update, context, task_id, text)


# ---------- команды ----------
# Кнопки закрывают всё, но команды из первой версии продолжают работать.

async def task_from_args(update: Update, context):
    """Задача по номеру из первого аргумента; без номера показывает список кнопками."""
    context.user_data.pop("pending", None)
    raw = context.args[0].lstrip("#") if context.args else ""
    if not (raw.isascii() and raw.isdigit()):
        await show_list(update)
        return None
    task = db.get_task(int(raw)) if len(raw) < 10 else None
    if task is None:
        await show(update, "Такой задачи нет.", kb.to_list())
    elif task["done_at"]:
        await show(update, f"✅ Уже готово: <s>{escape(task['title'])}</s>", kb.done(task["id"]))
        return None
    return task


async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("pending", None)
    await show(update, HELP, kb.menu())


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("pending", None)
    await show(update, "Отменено.", kb.menu())


async def cmd_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    text = " ".join(context.args)
    if text:
        await create(update, context, text)
    else:
        context.user_data.pop("pending", None)
        await show(update, NEW_HINT)


async def cmd_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("pending", None)
    await show_list(update)


async def cmd_today(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("pending", None)
    await show_today(update)


async def cmd_quiet(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("pending", None)
    await show(update, toggle_quiet())


async def cmd_schedule(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("pending", None)
    await show_habits(update)


async def cmd_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args:
        context.user_data.pop("pending", None)
        await show_done_picker(update)
        return
    if task := await task_from_args(update, context):
        await mark_done(update, task)


async def cmd_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if task := await task_from_args(update, context):
        title = " ".join(context.args[1:])
        if title and len(title) <= MAX_TITLE:
            db.rename_task(task["id"], title)
        await show_card(update, task["id"])


async def cmd_deadline(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if task := await task_from_args(update, context):
        if len(context.args) > 1:
            await change_date(update, context, task["id"], " ".join(context.args[1:]))
        else:
            await show_card(update, task["id"])


async def cmd_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if task := await task_from_args(update, context):
        await show(update, f"Удалить «{escape(task['title'])}»?", kb.confirm_delete(task["id"]))


async def cmd_setcat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if task := await task_from_args(update, context):
        cat = db.find_category(" ".join(context.args[1:]))
        if cat is None:
            await show(update, "В какую категорию?", kb.choose_category(task["id"], db.list_categories()))
            return
        db.set_task_category(task["id"], cat["id"])
        await show_card(update, task["id"])


async def cmd_categories(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("pending", None)
    await show_categories(update)


async def cmd_addcat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.args:
        await add_category(update, " ".join(context.args))
    else:
        await cmd_categories(update, context)


async def cmd_delcat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cat = db.find_category(" ".join(context.args))
    if cat is None:
        await cmd_categories(update, context)
    else:
        await handle_category_delete(update, cat["id"], confirmed=False)


# ---------- копия базы ----------

async def cmd_ask(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("pending", None)
    question = " ".join(context.args).strip()
    if question.lower() == "сброс":
        ai.forget(context.user_data)
        await show(update, ai.FORGOT)
    elif question:
        await ask_ai(update, context, question)
    else:
        await wait_question(update, context)


async def cmd_backup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("pending", None)
    await update.effective_chat.send_document(
        backup.snapshot(), filename=backup.filename(now().date()), caption=backup.CAPTION
    )


async def cmd_restore(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data["pending"] = {"kind": "restore"}
    await show(update, "Пришли файл копии (.db). Текущие данные заменятся.", kb.restore_cancel())


async def cmd_update(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Останавливает бота; скрипт запуска делает git pull и запускает заново."""
    db.set_meta("updating", "1")
    await update.effective_message.reply_text("Обновляюсь, вернусь через минуту.")
    context.application.stop_running()


def copy_date_text(name: str | None) -> str:
    """«Копия от 20 декабря» по имени файла hafiz-YYYY-MM-DD.db."""
    m = re.search(r"(\d{4})-(\d{2})-(\d{2})", name or "")
    try:
        day = datetime(int(m[1]), int(m[2]), int(m[3]), tzinfo=config.TZ) if m else None
    except ValueError:
        day = None
    return f"Копия от {parsing.format_date(day, now())}" if day else "Копия"


async def on_document(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    pending = context.user_data.get("pending")
    waiting = pending is not None and pending["kind"] == "restore"
    if not waiting and (message.caption or "").strip() != "/restore":
        await show(update, "Чтобы восстановить данные из файла, сначала отправь /restore.")
        return
    document = message.document
    if document.file_size and document.file_size > backup.MAX_SIZE:
        await show(update, "Файл больше 20 МБ, ничего не менял.")
        return
    try:
        data = bytes(await (await context.bot.get_file(document.file_id)).download_as_bytearray())
        summary = backup.validate(data)
    except backup.InvalidBackup:
        await show(update, "Это не копия базы Хафиза, ничего не менял.")
        return
    except TelegramError:
        await show(update, "Не получилось скачать файл, ничего не менял.")
        return
    context.user_data["pending"] = {"kind": "rs_confirm", "data": data}
    await show(
        update,
        f"{copy_date_text(document.file_name)}: задач {summary.tasks}, "
        f"дел в расписании {summary.habits}. Заменить текущие данные?",
        kb.restore_confirm(),
    )


async def confirm_restore(update: Update, pending: dict | None) -> str | None:
    """Сначала уходит копия текущих данных; не ушла — ничего не меняем."""
    if pending is None or pending["kind"] != "rs_confirm":
        return "Нечего заменять. Отправь /restore и файл копии."
    try:
        await update.effective_chat.send_document(
            backup.snapshot(), filename=f"hafiz-before-restore-{now():%Y-%m-%d}.db",
            caption=backup.BEFORE_CAPTION,
        )
    except Exception:
        log.exception("Не удалось отправить копию перед восстановлением")
        await show(update, "Не смог сохранить текущие данные, поэтому ничего не менял.")
        return None
    try:
        summary = backup.restore(pending["data"])
    except Exception:
        log.exception("Не удалось восстановить базу")
        await show(update, "Не получилось восстановить. Копия прежних данных — в файле выше.")
        return None
    await show(update, f"✅ Восстановил: задач {summary.tasks}, дел {summary.habits}")
    return None


# ---------- фон и запуск ----------

async def send_replacing(
    bot, key: str, text: str, markup=None, also: tuple[str, ...] = (), photo: bytes | None = None
) -> None:
    """Отправляет сообщение и убирает предыдущее с тем же ключом: в чате одно живое напоминание.

    also — другие ключи, которые теперь указывают на это же сообщение (общее напоминание).
    photo — тогда text идёт подписью под картинкой.
    """
    if photo is None:
        message = await bot.send_message(config.OWNER_CHAT_ID, text, reply_markup=markup)
    else:
        message = await bot.send_photo(config.OWNER_CHAT_ID, photo, caption=text or None, reply_markup=markup)
    old_ids = []
    for k in (key, *also):
        old = db.get_meta(k)
        db.set_meta(k, str(message.message_id))
        if old and old not in old_ids:
            old_ids.append(old)
    for old in old_ids:
        try:
            await bot.delete_message(config.OWNER_CHAT_ID, int(old))
        except TelegramError:
            # Старше 48 часов удалить нельзя — хотя бы снимаем кнопки.
            try:
                await bot.edit_message_reply_markup(config.OWNER_CHAT_ID, int(old), reply_markup=None)
            except TelegramError:
                pass


def caption_length(text: str) -> int:
    """Длина так, как её считает Telegram: без разметки, в единицах UTF-16."""
    return len(unescape(re.sub(r"<[^>]+>", "", text)).encode("utf-16-le")) // 2


async def send_morning(bot, text: str, overdue: list[reminders.TaskState]) -> None:
    """Одно утреннее сообщение: картинка дня с планом и «Хвостами».

    Не влезает в подпись — под картинкой короткий заголовок, а весь текст следом.
    """
    current = now()
    markup = kb.morning([(t.id, t.title) for t in overdue[:reminders.TAILS_MAX]])
    try:
        image = dayview.image(current)
    except Exception:  # без картинки план всё равно должен прийти
        log.exception("Не удалось нарисовать картинку дня")
        await send_replacing(bot, "msg:digest", text, markup, ("msg:tails",))
        return
    short = caption_length(text) <= PHOTO_CAPTION_MAX
    title = text if short else f"☀️ <b>План на {parsing.format_date(current, current)}</b>"
    try:
        if short:
            await send_replacing(bot, "msg:digest", title, markup, ("msg:tails",), photo=image)
            return
        await send_replacing(bot, "msg:digest", title, photo=image)
    except TelegramError:  # картинка не ушла — план всё равно отправляем текстом
        log.exception("Не удалось отправить картинку дня")
        if short:
            await send_replacing(bot, "msg:digest", text, markup, ("msg:tails",))
            return
    await send_replacing(bot, "msg:tails", text, markup)


async def send_report(bot, text: str, image: bytes) -> None:
    """Картинка с итогами. Подпись — до 1024 символов; длинные итоги идут отдельным сообщением."""
    if len(re.sub(r"<[^>]+>", "", text)) <= CAPTION_LIMIT:
        await bot.send_photo(config.OWNER_CHAT_ID, image, caption=text)
        return
    title, rest = text.split("\n\n", 1)
    await bot.send_photo(config.OWNER_CHAT_ID, image, caption=title)
    await bot.send_message(config.OWNER_CHAT_ID, rest)


async def reminder_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    bot_ = context.bot

    async def send_reminder(reminder: reminders.Reminder) -> None:
        await send_replacing(
            bot_, f"msg:task:{reminder.task_id}", reminder.text, kb.reminder(reminder.task_id)
        )

    async def send_digest(text: str, overdue: list[reminders.TaskState]) -> None:
        await send_morning(bot_, text, overdue)

    async def send_weekly(text: str, image: bytes) -> None:
        await send_report(bot_, text, image)

    async def send_fast_eve(day: date, text: str) -> None:
        await send_replacing(bot_, "msg:fast", text, kb.fast_eve(day))

    async def send_iftar(text: str) -> None:
        await send_replacing(bot_, "msg:iftar", text)

    async def send_habit(ask: habits.Ask) -> None:
        if ask.group:
            view = habits.group_view(ask.group)
            keys = tuple(f"msg:habit:{i}" for i in ask.members)
            await send_replacing(bot_, keys[0], ask.text, kb.group(ask.group, list(view.items)), keys[1:])
            return
        habit = habits.get(ask.habit_id)
        await send_replacing(
            bot_, f"msg:habit:{ask.habit_id}", ask.text,
            kb.habit_ask(ask.habit_id, ask.day, habit.target if habit else None),
        )

    async def send_evening(view: habits.Evening) -> None:
        await send_replacing(bot_, "msg:evening", view.text, evening_markup(view))

    await reminders.check_and_send(now(), send_reminder)
    await habits.check_evening(now(), send_evening)  # раньше вопросов: итог заменяет повторы
    await habits.check_and_send(now(), send_habit)
    await habits.check_weekly(now(), send_weekly)
    await habits.check_monthly(now(), send_weekly)
    await habits.check_fasting_eve(now(), send_fast_eve)
    await habits.check_iftar(now(), send_iftar)
    await reminders.check_digest(now(), send_digest)

    async def send_backup(data: bytes, name: str) -> None:
        await bot_.send_document(
            config.OWNER_CHAT_ID, data, filename=name, caption=backup.CAPTION,
            disable_notification=True,
        )

    await backup.check_and_send(now(), send_backup)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Ошибка при обработке обновления", exc_info=context.error)


async def set_avatar(app: Application) -> None:
    """Ставит аватарку, только если файл изменился с прошлого раза."""
    if not AVATAR.exists():
        return
    data = AVATAR.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if db.get_meta("avatar") == digest:
        return
    await app.bot.set_my_profile_photo(InputProfilePhotoStatic(data))
    db.set_meta("avatar", digest)


async def post_init(app: Application) -> None:
    """Оформление профиля. Если Telegram откажет, бот всё равно запустится."""
    steps = (
        lambda: app.bot.set_my_commands([BotCommand(c, d) for c, d in COMMANDS]),
        lambda: app.bot.set_my_description(DESCRIPTION),
        lambda: app.bot.set_my_short_description(SHORT_DESCRIPTION),
        lambda: set_avatar(app),
    )
    for step in steps:
        try:
            await step()
        except TelegramError as error:
            log.warning("Не удалось обновить профиль бота: %s", error)
    if db.get_meta("updating"):
        db.delete_meta("updating")
        version = escape(os.getenv("HAFIZ_VERSION", "").strip() or "без git")
        try:
            await app.bot.send_message(config.OWNER_CHAT_ID, f"✅ Обновился: {version}")
        except TelegramError as error:
            log.warning("Не удалось сообщить об обновлении: %s", error)


def build_app(request=None) -> Application:
    """request подменяется в тестах, чтобы не ходить в Telegram."""
    builder = (
        Application.builder()
        .token(config.BOT_TOKEN)
        .defaults(Defaults(parse_mode=ParseMode.HTML))
        .post_init(post_init)
    )
    if request is not None:
        builder = builder.request(request)
    app = builder.build()
    owner = filters.Chat(chat_id=config.OWNER_CHAT_ID)

    handlers = {
        "start": cmd_help, "help": cmd_help, "cancel": cmd_cancel, "add": cmd_add,
        "today": cmd_today, "quiet": cmd_quiet, "list": cmd_list, "schedule": cmd_schedule, "done": cmd_done, "edit": cmd_edit, "deadline": cmd_deadline,
        "delete": cmd_delete, "categories": cmd_categories, "addcat": cmd_addcat,
        "delcat": cmd_delcat, "setcat": cmd_setcat,
        "backup": cmd_backup, "restore": cmd_restore, "update": cmd_update, "ask": cmd_ask,
    }
    new_message = filters.UpdateType.MESSAGE  # правка старого сообщения не создаёт задачу
    for name, func in handlers.items():
        app.add_handler(CommandHandler(name, func, filters=owner & new_message))
    app.add_handler(MessageHandler(owner & new_message & filters.TEXT & ~filters.COMMAND, on_text))
    app.add_handler(MessageHandler(owner & new_message & filters.Document.ALL, on_document))
    app.add_handler(CallbackQueryHandler(on_button))
    app.add_error_handler(on_error)

    if app.job_queue is None:
        raise SystemExit('Нужен JobQueue: pip install "python-telegram-bot[job-queue]"')
    app.job_queue.run_repeating(reminder_job, interval=config.CHECK_INTERVAL_SEC, first=5)
    return app


def main() -> None:
    config.validate()
    db.init_db()
    log.info("Хафиз запущен, база: %s", config.DB_PATH)
    build_app().run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
