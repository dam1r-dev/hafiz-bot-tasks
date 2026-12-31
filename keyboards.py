"""Клавиатуры. callback_data имеет вид «действие:id[:значение]» (лимит Telegram — 64 байта)."""
from datetime import date, datetime, time, timedelta

from telegram import InlineKeyboardButton as Button
from telegram import InlineKeyboardMarkup as Markup
from telegram import ReplyKeyboardMarkup

import parsing
from config import TZ

MENU_TODAY = "☀️ Сегодня"
MENU_LIST = "📋 Мои задачи"
MENU_HABITS = "🔁 Расписание"
MENU_NEW = "➕ Новая"
MENU_CATS = "📁 Категории"

MAX_TASK_BUTTONS = 30


def menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        [[MENU_TODAY], [MENU_LIST, MENU_HABITS], [MENU_NEW, MENU_CATS]], resize_keyboard=True, is_persistent=True
    )


def reminder(task_id: int) -> Markup:
    return Markup([[
        Button("✅ Готово", callback_data=f"done:{task_id}"),
        Button("⏰ +1 ч", callback_data=f"hour:{task_id}"),
        Button("📅 Дата", callback_data=f"move:{task_id}"),
    ]])


def card(task_id: int, has_deadline: bool, repeating: bool = False) -> Markup:
    row = [Button("📅 Перенести" if has_deadline else "📅 Дедлайн", callback_data=f"move:{task_id}")]
    if has_deadline:
        row.insert(0, Button("⏰ +1 час", callback_data=f"hour:{task_id}"))
    rows = [
        [Button("✅ Готово", callback_data=f"done:{task_id}")],
        row,
        [Button("📁 Категория", callback_data=f"cat:{task_id}"),
         Button("✏️ Название", callback_data=f"name:{task_id}")],
    ]
    if repeating:
        rows.append([Button("🔁 Не повторять", callback_data=f"norepeat:{task_id}")])
    rows.append([Button("🗑 Удалить", callback_data=f"del:{task_id}"),
                 Button("⬅️ К списку", callback_data="list")])
    return Markup(rows)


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


def tails(items: list[tuple[int, str]]) -> Markup:
    """«Хвосты»: по строке на задачу — готово, на сегодня, другая дата."""
    return Markup([
        [Button(f"✅ {parsing.shorten(title, 20)}", callback_data=f"tl_done:{task_id}"),
         Button("📅 Сегодня", callback_data=f"tl_today:{task_id}"),
         Button("🗓", callback_data=f"move:{task_id}")]
        for task_id, title in items
    ])


def morning(items: list[tuple[int, str]]) -> Markup:
    """Утреннее сообщение: кнопки «Хвостов» и переход в «Сегодня»."""
    return Markup([*tails(items).inline_keyboard, [Button("☀️ Сегодня", callback_data="today")]])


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


# ---------- расписание ----------
# В кнопках дня лежит date.toordinal(): ответ на вчерашний вопрос засчитается вчерашнему дню.

HABIT_TIMES = tuple(time(h) for h in (6, 7, 8, 9, 12, 15, 18, 19, 20, 21, 22))
_DAY_NAMES = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")


def plus_row(habit_id: int, day: date, target: int, action: str) -> list[Button]:
    """+N к счётчику. action: h_add — в вопросе, h_addc — в карточке."""
    steps = (1, 5) if target < 10 else (10, 33, 100)
    return [Button(f"+{n}", callback_data=f"{action}:{habit_id}:{day.toordinal()}:{n}")
            for n in steps if n <= target]


def habit_ask(habit_id: int, day: date, target: int | None = None) -> Markup:
    key = f"{habit_id}:{day.toordinal()}"
    rows = [plus_row(habit_id, day, target, "h_add")] if target else []
    return Markup(rows + [
        [Button("✅ Готово", callback_data=f"h_done:{key}"),
         Button("❌ Не сделал", callback_data=f"h_miss:{key}")],
        [Button("⏰ +1 ч", callback_data=f"h_later:{key}"),
         Button("⏭ Пропуск", callback_data=f"h_skip:{key}")],
    ])


def group(gid: int, items: list[tuple[int, str]]) -> Markup:
    """Одно сообщение про несколько дел. Всё отмечено — остаётся только переход к расписанию."""
    rows = [
        [Button(parsing.shorten(f"✅ {title}", 40), callback_data=f"g_done:{gid}:{habit_id}"),
         Button("❌", callback_data=f"g_miss:{gid}:{habit_id}")]
        for habit_id, title in items[:MAX_TASK_BUTTONS]
    ]
    rows.append([Button("⏰ +1 ч", callback_data=f"g_later:{gid}")] if items
                else [Button("🔁 Расписание", callback_data="habits")])
    return Markup(rows)


def evening(day: date, items: list[tuple[int, str]]) -> Markup:
    """Вечерний итог: день в кнопках, чтобы после полуночи отметка попала в нужный день."""
    rows = [
        [Button(parsing.shorten(f"✅ {title}", 40), callback_data=f"ev_done:{habit_id}:{day.toordinal()}"),
         Button("❌", callback_data=f"ev_miss:{habit_id}:{day.toordinal()}")]
        for habit_id, title in items[:MAX_TASK_BUTTONS]
    ]
    rows.append([Button("☀️ Сегодня", callback_data="today"),
                 Button("🔁 Расписание", callback_data="habits")])
    return Markup(rows)


def habit_answered(habit_id: int, day: date) -> Markup:
    return Markup([[Button("↩️ Отменить", callback_data=f"h_undo:{habit_id}:{day.toordinal()}"),
                    Button("🔁 Расписание", callback_data="habits")]])


def habit_card(
    habit_id: int, ready: bool, paused: bool, today: date | None, status: str | None,
    target: int | None = None, fasting: bool | None = None,
) -> Markup:
    """today — если дело стоит на сегодня. fasting — None: кнопки «Пост» нет."""
    rows = []
    if today is not None:
        key = f"{habit_id}:{today.toordinal()}"
        if target and status is None:
            rows.append(plus_row(habit_id, today, target, "h_addc"))
        row = []
        if status != "done":
            row.append(Button("✅ Сделано", callback_data=f"h_done:{key}"))
        if status != "missed":
            row.append(Button("❌ Не сделал", callback_data=f"h_miss:{key}"))
        rows.append(row)
        if status in ("done", "skipped", "missed"):
            rows.append([Button("↩️ Снять отметку", callback_data=f"h_undo:{key}")])
    rows.append([Button("📅 Дни", callback_data=f"h_days:{habit_id}"),
                 Button("🕒 Время", callback_data=f"h_time:{habit_id}")])
    row = [Button("✏️ Название", callback_data=f"h_name:{habit_id}")]
    if ready:
        row.append(Button("▶️ Включить" if paused else "⏸ Пауза", callback_data=f"h_pause:{habit_id}"))
    rows.append(row)
    row = [Button("🔢 Счётчик", callback_data=f"h_goal:{habit_id}")]
    if fasting is not None:
        row.append(Button("🌙 Пост: вкл" if fasting else "🌙 Пост: выкл", callback_data=f"h_fast:{habit_id}"))
    rows.append(row)
    rows.append([Button("🗑 Удалить", callback_data=f"h_del:{habit_id}"),
                 Button("⬅️ К расписанию", callback_data="habits")])
    return Markup(rows)


def habit_days(habit_id: int, days: tuple[int, ...]) -> Markup:
    buttons = [
        Button(f"✅ {name}" if i in days else name, callback_data=f"h_day:{habit_id}:{i}")
        for i, name in enumerate(_DAY_NAMES)
    ]
    return Markup([
        buttons[:4], buttons[4:],
        [Button("Каждый день", callback_data=f"h_all:{habit_id}"),
         Button("➡️ Дальше", callback_data=f"h_ok:{habit_id}")],
    ])


def habit_times(habit_id: int) -> Markup:
    buttons = [
        Button(f"{t:%H:%M}", callback_data=f"h_at:{habit_id}:{t.hour * 60 + t.minute}")
        for t in HABIT_TIMES
    ]
    rows = [buttons[i:i + 4] for i in range(0, len(buttons), 4)]
    rows.append([Button("⬅️ Назад", callback_data=f"habit:{habit_id}")])
    return Markup(rows)


def habits(items: list[tuple[int, str]]) -> Markup:
    rows = [
        [Button(parsing.shorten(label, 50), callback_data=f"habit:{habit_id}")]
        for habit_id, label in items[:MAX_TASK_BUTTONS]
    ]
    row = [Button("➕ Добавить дело", callback_data="habitnew")]
    if items:
        row.append(Button("📊 Статистика", callback_data="hstats"))
    rows.append(row)
    return Markup(rows)


def confirm_habit_delete(habit_id: int) -> Markup:
    return Markup([[Button("🗑 Да, удалить", callback_data=f"h_delyes:{habit_id}"),
                    Button("⬅️ Назад", callback_data=f"habit:{habit_id}")]])


def back_to_habit(habit_id: int) -> Markup:
    return Markup([[Button("⬅️ Назад", callback_data=f"habit:{habit_id}")]])


def to_habits() -> Markup:
    return Markup([[Button("🔁 К расписанию", callback_data="habits")]])


def today(items: list[tuple[str, str]], fix: bool = False, quiet: bool = False) -> Markup:
    """items: (подпись, callback_data) для ещё не сделанного."""
    rows = []
    for label, data in items[:MAX_TASK_BUTTONS]:
        row = [Button(parsing.shorten(f"✅ {label}", 50), callback_data=data)]
        if data.startswith(("t_h:", "t_hc:")):  # дело из расписания можно отметить и как несделанное
            row.append(Button("❌", callback_data="t_hx:" + data.split(":", 1)[1]))
        rows.append(row)
    if fix:
        rows.append([Button("✏️ Исправить отметку", callback_data="t_fix")])
    rows.append([Button("🖼 День", callback_data="dayimg"),
                 Button("🔔 Обычно" if quiet else "🔕 Тише", callback_data="quiet")])
    rows.append([Button("📋 Задачи", callback_data="list"),
                 Button("🔁 Расписание", callback_data="habits")])
    rows.append([Button("🤖 Спросить", callback_data="ask")])
    return Markup(rows)


def today_fix(items: list[tuple[str, str]]) -> Markup:
    rows = [[Button(parsing.shorten(f"↩️ {label}", 50), callback_data=data)]
            for label, data in items[:MAX_TASK_BUTTONS]]
    rows.append([Button("⬅️ Назад", callback_data="today")])
    return Markup(rows)


def stats() -> Markup:
    return Markup([[Button("📈 График недели", callback_data="hchart"),
                    Button("🗓 Месяц", callback_data="hmonth")],
                   [Button("🔁 К расписанию", callback_data="habits")]])


def fast_eve(day: date) -> Markup:
    """Вечерний вопрос про завтрашний пост; день — в кнопках."""
    return Markup([[Button("✅ Буду", callback_data=f"f_yes:{day.toordinal()}"),
                    Button("⏭ Не в этот раз", callback_data=f"f_no:{day.toordinal()}")]])


def fast_skipped(day: date) -> Markup:
    return Markup([[Button("↩️ Отменить", callback_data=f"f_undo:{day.toordinal()}"),
                    Button("🔁 Расписание", callback_data="habits")]])


# ---------- копия базы ----------

def restore_cancel() -> Markup:
    return Markup([[Button("⬅️ Отмена", callback_data="rs_no")]])


def restore_confirm() -> Markup:
    return Markup([[Button("✅ Заменить", callback_data="rs_yes"),
                    Button("⬅️ Отмена", callback_data="rs_no")]])
