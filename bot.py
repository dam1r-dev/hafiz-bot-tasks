"""Хафиз — Telegram-бот задач и дедлайнов. Запуск: python bot.py"""
import logging
from collections import defaultdict
from datetime import datetime

from telegram import BotCommand, Update
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

import config
import db
import parsing
import reminders

logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO)
# httpx пишет в лог URL запросов, а в них токен бота.
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("hafiz")

NO_CATEGORY = "Без категории"
DATE_HINT = "Примеры: 17.12 · 17.12 18:00 · 17 декабря 18:00 · пятница"
YES = {"да", "д", "yes", "y", "ок", "ok"}

HELP = (
    "/add <название> — новая задача\n"
    "/list — список задач\n"
    "/done <id> — выполнено\n"
    "/edit <id> <название> — переименовать\n"
    "/deadline <id> <дата> — сменить дедлайн\n"
    "/delete <id> — удалить\n"
    "/categories — категории\n"
    "/addcat <название> · /delcat <название>\n"
    "/setcat <id> <категория>\n"
    "/cancel — отменить ввод"
)

COMMANDS = [
    ("add", "Новая задача"), ("list", "Список задач"), ("done", "Отметить выполненной"),
    ("edit", "Переименовать"), ("deadline", "Сменить дедлайн"), ("delete", "Удалить"),
    ("categories", "Категории"), ("addcat", "Добавить категорию"),
    ("delcat", "Удалить категорию"), ("setcat", "Назначить категорию"),
    ("cancel", "Отменить ввод"), ("help", "Справка"),
]


def now() -> datetime:
    return datetime.now(config.TZ)


def is_yes(text: str) -> bool:
    return text.strip().lower().strip(".!") in YES


async def reply(update: Update, text: str) -> None:
    await update.effective_message.reply_text(text)


async def get_task_from_args(update: Update, context: ContextTypes.DEFAULT_TYPE, usage: str):
    """Берёт id из первого аргумента. Возвращает (row, остальные аргументы) или (None, None)."""
    if not context.args or not context.args[0].lstrip("#").isdigit():
        await reply(update, f"Формат: {usage}")
        return None, None
    task_id = int(context.args[0].lstrip("#"))
    task = db.get_task(task_id)
    if task is None:
        await reply(update, f"Задачи #{task_id} нет.")
        return None, None
    return task, context.args[1:]


# ---------- дедлайн: ввод и подтверждение ----------

async def propose_deadline(update: Update, context, task_id: int, text: str) -> None:
    dt = parsing.parse_deadline(text, now())
    if dt is None:
        context.user_data["pending"] = {"kind": "deadline_input", "task_id": task_id}
        await reply(update, f"Не понял дату. {DATE_HINT}")
        return
    if dt <= now():
        context.user_data["pending"] = {"kind": "deadline_input", "task_id": task_id}
        await reply(update, f"{parsing.format_dt(dt, now())} уже прошло. Введите другую дату.")
        return
    context.user_data["pending"] = {
        "kind": "deadline_confirm", "task_id": task_id, "deadline": db.to_iso(dt),
    }
    await reply(update, f"Дедлайн: {parsing.format_dt(dt, now())}. Верно? «да» или введите заново.")


async def apply_deadline(update: Update, context, pending: dict) -> None:
    context.user_data.pop("pending", None)
    deadline = db.from_iso(pending["deadline"])
    stage = reminders.initial_stage(deadline, now())
    if not db.set_deadline(pending["task_id"], deadline, stage):
        await reply(update, "Задача уже удалена.")
        return
    await reply(update, f"✅ #{pending['task_id']}: дедлайн {parsing.format_dt(deadline, now())}")


# ---------- команды ----------

async def cmd_help(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await reply(update, HELP)


async def cmd_cancel(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    context.user_data.pop("pending", None)
    await reply(update, "Отменено.")


async def cmd_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    title = " ".join(context.args).strip()
    if not title:
        await reply(update, "Формат: /add <название>")
        return
    task_id = db.add_task(title, now())
    context.user_data["pending"] = {"kind": "deadline_input", "task_id": task_id}
    await reply(update, f"#{task_id} {title}\nДедлайн? {DATE_HINT}")


async def cmd_list(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    tasks = db.list_open_tasks()
    if not tasks:
        await reply(update, "Задач нет.")
        return
    current = now()
    groups: dict[str, list] = defaultdict(list)
    for t in tasks:
        groups[t["category"] or NO_CATEGORY].append(t)

    far = datetime.max.replace(tzinfo=config.TZ)
    names = sorted((n for n in groups if n != NO_CATEGORY), key=str.casefold)
    if NO_CATEGORY in groups:
        names.append(NO_CATEGORY)

    blocks = []
    for name in names:
        lines = [f"📁 {name}"]
        for t in sorted(groups[name], key=lambda r: db.from_iso(r["deadline_at"]) or far):
            deadline = db.from_iso(t["deadline_at"])
            if deadline is None:
                when = "без дедлайна"
            else:
                left = parsing.format_remaining(deadline - current)
                when = f"{parsing.format_dt(deadline, current)} ({left})"
            lines.append(f"#{t['id']} {t['title']} — {when}")
        blocks.append("\n".join(lines))
    await reply(update, "\n\n".join(blocks))


async def cmd_done(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    task, _ = await get_task_from_args(update, context, "/done <id>")
    if task is None:
        return
    if db.set_done(task["id"], now()):
        await reply(update, f"✅ Готово: {task['title']}")
    else:
        await reply(update, "Уже выполнена.")


async def cmd_edit(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    task, rest = await get_task_from_args(update, context, "/edit <id> <новое название>")
    if task is None:
        return
    title = " ".join(rest).strip()
    if not title:
        await reply(update, "Формат: /edit <id> <новое название>")
        return
    db.rename_task(task["id"], title)
    await reply(update, f"✏️ #{task['id']}: {title}")


async def cmd_deadline(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    task, rest = await get_task_from_args(update, context, "/deadline <id> <дата>")
    if task is None:
        return
    if task["done_at"]:
        await reply(update, "Задача уже выполнена.")
        return
    text = " ".join(rest).strip()
    if not text:
        context.user_data["pending"] = {"kind": "deadline_input", "task_id": task["id"]}
        await reply(update, f"Новый дедлайн для #{task['id']}? {DATE_HINT}")
        return
    await propose_deadline(update, context, task["id"], text)


async def cmd_delete(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    task, _ = await get_task_from_args(update, context, "/delete <id>")
    if task is None:
        return
    context.user_data["pending"] = {"kind": "delete_confirm", "task_id": task["id"]}
    await reply(update, f"Удалить #{task['id']} {task['title']}? «да» / «нет»")


async def cmd_categories(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    cats = db.list_categories()
    await reply(update, "\n".join(c["name"] for c in cats) if cats else "Категорий нет.")


async def cmd_addcat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    name = " ".join(context.args).strip()
    if not name:
        await reply(update, "Формат: /addcat <название>")
        return
    if name.casefold() == NO_CATEGORY.casefold() or db.find_category(name):
        await reply(update, "Такая категория уже есть.")
        return
    db.add_category(name)
    await reply(update, f"➕ {name}")


async def cmd_delcat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    name = " ".join(context.args).strip()
    if not name:
        await reply(update, "Формат: /delcat <название>")
        return
    cat = db.find_category(name)
    if cat is None:
        await reply(update, "Нет такой категории.")
        return
    moved = db.delete_category(cat["id"])
    suffix = f" Задач в «{NO_CATEGORY}»: {moved}." if moved else ""
    await reply(update, f"🗑 {cat['name']} удалена.{suffix}")


async def cmd_setcat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    task, rest = await get_task_from_args(update, context, "/setcat <id> <категория>")
    if task is None:
        return
    name = " ".join(rest).strip()
    if not name:
        await reply(update, "Формат: /setcat <id> <категория>")
        return
    if name in ("-", "—") or name.casefold() == NO_CATEGORY.casefold():
        db.set_task_category(task["id"], None)
        await reply(update, f"#{task['id']} → {NO_CATEGORY}")
        return
    cat = db.find_category(name)
    if cat is None:
        await reply(update, "Нет такой категории. /categories")
        return
    db.set_task_category(task["id"], cat["id"])
    await reply(update, f"#{task['id']} → {cat['name']}")


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Обычный текст — ответ на вопрос бота (дата или «да»)."""
    pending = context.user_data.get("pending")
    text = update.effective_message.text.strip()
    if not pending:
        await reply(update, "Не понял. /help")
        return

    if pending["kind"] == "delete_confirm":
        context.user_data.pop("pending", None)
        if is_yes(text) and db.delete_task(pending["task_id"]):
            await reply(update, "🗑 Удалено.")
        else:
            await reply(update, "Не удаляю.")
        return

    if pending["kind"] == "deadline_confirm" and is_yes(text):
        await apply_deadline(update, context, pending)
        return

    await propose_deadline(update, context, pending["task_id"], text)


# ---------- фон и запуск ----------

async def reminder_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    async def send(text: str) -> None:
        await context.bot.send_message(chat_id=config.OWNER_CHAT_ID, text=text)

    await reminders.check_and_send(now(), send)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    log.error("Ошибка при обработке обновления", exc_info=context.error)


async def post_init(app: Application) -> None:
    await app.bot.set_my_commands([BotCommand(c, d) for c, d in COMMANDS])


def build_app() -> Application:
    app = Application.builder().token(config.BOT_TOKEN).post_init(post_init).build()
    owner = filters.Chat(chat_id=config.OWNER_CHAT_ID)

    handlers = {
        "start": cmd_help, "help": cmd_help, "cancel": cmd_cancel, "add": cmd_add,
        "list": cmd_list, "done": cmd_done, "edit": cmd_edit, "deadline": cmd_deadline,
        "delete": cmd_delete, "categories": cmd_categories, "addcat": cmd_addcat,
        "delcat": cmd_delcat, "setcat": cmd_setcat,
    }
    for name, func in handlers.items():
        app.add_handler(CommandHandler(name, func, filters=owner))
    app.add_handler(MessageHandler(owner & filters.TEXT & ~filters.COMMAND, on_text))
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
