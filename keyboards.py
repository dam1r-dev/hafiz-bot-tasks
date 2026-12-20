"""Клавиатуры. callback_data имеет вид «действие:id[:значение]» (лимит Telegram — 64 байта)."""
from datetime import datetime, time, timedelta

from telegram import InlineKeyboardButton as Button
from telegram import InlineKeyboardMarkup as Markup
from telegram import ReplyKeyboardMarkup

import parsing
from config import TZ

MENU_LIST = "📋 Мои задачи"
MENU_NEW = "➕ Новая"
MENU_CATS = "📁 Категории"

MAX_TASK_BUTTONS = 30


def menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[MENU_LIST], [MENU_NEW, MENU_CATS]], resize_keyboard=True, is_persistent=True
    )


def reminder(task_id: int) -> Markup:
    return Markup([
        [Button("✅ Готово", callback_data=f"done:{task_id}")],
        [Button("⏰ +1 час", callback_data=f"hour:{task_id}"),
         Button("📅 Перенести", callback_data=f"move:{task_id}")],
    ])


def card(task_id: int, has_deadline: bool) -> Markup:
    row = [Button("📅 Перенести" if has_deadline else "📅 Дедлайн", callback_data=f"move:{task_id}")]
    if has_deadline:
        row.insert(0, Button("⏰ +1 час", callback_data=f"hour:{task_id}"))
    return Markup([
        [Button("✅ Готово", callback_data=f"done:{task_id}")],
        row,
        [Button("📁 Категория", callback_data=f"cat:{task_id}"),
         Button("✏️ Название", callback_data=f"name:{task_id}")],
        [Button("🗑 Удалить", callback_data=f"del:{task_id}"),
         Button("⬅️ К списку", callback_data="list")],
    ])


def confirm_date(task_id: int) -> Markup:
    """Под распознанной датой."""
    return Markup([
        [Button("✅ Верно", callback_data=f"task:{task_id}"),
         Button("✏️ Другая дата", callback_data=f"move:{task_id}")],
        [Button("📁 Категория", callback_data=f"cat:{task_id}"),
         Button("🗑 Удалить", callback_data=f"del:{task_id}")],
    ])


def dates(task_id: int, deadline: datetime | None, now: datetime) -> Markup:
    """Быстрый выбор даты. Время существующего дедлайна сохраняется."""
    now = now.astimezone(TZ)
    at = deadline.astimezone(TZ).time() if deadline else parsing.DEFAULT_TIME

    def button(label: str, dt: datetime) -> Button:
        return Button(label, callback_data=f"set:{task_id}:{int(dt.timestamp())}")

    def on_day(days: int, t: time) -> datetime:
        return datetime.combine(now.date() + timedelta(days=days), t, tzinfo=TZ)

    today = on_day(0, at)
    if today <= now:
        today = on_day(0, parsing.DEFAULT_TIME)
    options = [("Сегодня", today), ("Завтра", on_day(1, at)),
               ("Через 3 дня", on_day(3, at)), ("Через неделю", on_day(7, at))]
    buttons = [button(f"{name}, {dt:%H:%M}", dt) for name, dt in options]
    return Markup([
        buttons[:2], buttons[2:],
        [Button("⬅️ Назад", callback_data=f"task:{task_id}")],
    ])


def done(task_id: int) -> Markup:
    return Markup([[Button("↩️ Вернуть", callback_data=f"undo:{task_id}"),
                    Button("📋 К списку", callback_data="list")]])


def confirm_delete(task_id: int) -> Markup:
    return Markup([[Button("🗑 Да, удалить", callback_data=f"delyes:{task_id}"),
                    Button("⬅️ Назад", callback_data=f"task:{task_id}")]])


def back_to_task(task_id: int) -> Markup:
    return Markup([[Button("⬅️ Назад", callback_data=f"task:{task_id}")]])


def to_list() -> Markup:
    return Markup([[Button("📋 К списку", callback_data="list")]])


def tasks(items: list[tuple[int, str]], action: str) -> Markup:
    """Список задач кнопками. action: «task» — открыть карточку, «done» — сразу отметить."""
    rows = [
        [Button(parsing.shorten(label, 50), callback_data=f"{action}:{task_id}")]
        for task_id, label in items[:MAX_TASK_BUTTONS]
    ]
    if action == "task":
        rows.append([Button("✅ Отметить готовое", callback_data="pickdone")])
    else:
        rows.append([Button("⬅️ К списку", callback_data="list")])
    return Markup(rows)


def choose_category(task_id: int, categories) -> Markup:
    buttons = [
        Button(parsing.shorten(c["name"], 30), callback_data=f"setcat:{task_id}:{c['id']}")
        for c in categories
    ]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    rows.append([Button("Без категории", callback_data=f"setcat:{task_id}:0"),
                 Button("⬅️ Назад", callback_data=f"task:{task_id}")])
    return Markup(rows)


def categories(items) -> Markup:
    rows = [
        [Button(f"🗑 {parsing.shorten(c['name'], 40)}", callback_data=f"catdel:{c['id']}")]
        for c in items
    ]
    rows.append([Button("➕ Добавить категорию", callback_data="catnew")])
    return Markup(rows)


def confirm_category_delete(category_id: int) -> Markup:
    return Markup([[Button("🗑 Да, удалить", callback_data=f"catdelyes:{category_id}"),
                    Button("⬅️ Назад", callback_data="cats")]])


def back_to_categories() -> Markup:
    return Markup([[Button("⬅️ Назад", callback_data="cats")]])
